"""No model, files, saved chats or GTK needed to resolve a follow-up."""
import unittest

from panel.image_retry import resolve, tool_prompt


def direct(text, **metadata):
    return {"role": "user", "direct": metadata,
            "parts": [{"type": "text", "text": text}, {"type": "image", "path": "/picture.png"}]}


def made(prompt):
    return {"role": "assistant", "parts": [
        {"type": "tool", "name": "wi_image", "status": "completed", "input": "prompt=short…",
         "recipe": {"prompt": prompt, "preset": "fast", "seed": 5, "size": "square"}},
        {"type": "image", "path": "/picture.png"},
        {"type": "text", "text": "I cannot change the size."}]}


class ImageRetry(unittest.TestCase):
    def test_manual_retry_recovers_chat_tool_subject_without_old_settings(self):
        request = "try again with the settings i toggled manually"
        prompt = "Panoramic mountain wallpaper, snow and fog"
        messages = [{"role": "user", "parts": [{"type": "text", "text": "make a wallpaper"}]}, made(prompt)]
        self.assertEqual(resolve(request, messages), prompt)
        # Recover even after an earlier app rendered those words and judged its own output.
        messages.extend([direct(request, rendered_prompt=request + ". A studio portrait."),
                         {"role": "user", "check": True}, {"role": "assistant", "parts": [
                             {"type": "text", "text": "The portrait doesn't match."}]}])
        self.assertEqual(resolve("Can you try that again with my new settings please?", messages), prompt)

    def test_current_prompt_keeps_the_original_brief(self):
        messages = [direct("Three peaks", rendered_prompt="Three peaks. Backlit ridges.")]
        for retry in ("Try again.", "redo that", "please retry", "regenerate", "Another variation",
                      "same prompt, use these settings", "run it again using my current settings"):
            with self.subTest(retry=retry):
                self.assertEqual(resolve(retry, messages), "Three peaks")
        self.assertEqual(resolve("Try again, but with more fog", messages), "Three peaks\nmore fog")

    def test_no_search_across_other_turns_or_chats(self):
        for messages in ([], [{"role": "user", "parts": [{"type": "text", "text": "other request"}]}],
                         [made("Forest"), {"role": "user"}, {"role": "assistant"}],
                         [made("Forest"), {"role": "summary"}],
                         [made("Forest"), direct("Cabin", state="making")],
                         [made("Forest"), direct("")]):
            with self.subTest(messages=messages), self.assertRaisesRegex(ValueError, "Select"):
                resolve("try again", messages)
        messages = [made("Forest"), direct("Lake"), {"role": "user"}]
        self.assertEqual(resolve("retry", messages, "m0:i0"), "Forest")
        self.assertEqual(resolve("retry", messages, "m1:made"), "Lake")
        with self.assertRaises(ValueError):
            resolve("retry", [made("Bridge")], "m1:made")

    def test_only_completed_image_tool_results(self):
        for key, value in [("name", "wi_work"), ("status", "running"), ("status", "error")]:
            msg = made("Sea")
            msg["parts"][0][key] = value
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                resolve("try again", [made("Forest"), msg])
        msg = made("Sea")
        msg["parts"].pop(1)
        with self.assertRaises(ValueError):
            resolve("try again", [made("Forest"), msg])

    def test_legacy_prompt_order_and_truncation(self):
        msg = made("Sea")
        tool = msg["parts"][0]
        tool.pop("recipe")
        tool["input"] = "preset=fast, size=wide, prompt=a mountain, at dusk, steps=9, seed=7"
        self.assertEqual(resolve("try again", [msg]), "a mountain, at dusk")
        tool["input"] = "prompt=a mountain, at dusk…"
        self.assertEqual(tool_prompt(tool), "a mountain, at dusk")
        with self.assertRaises(ValueError):
            resolve("try again", [msg])

    def test_no_implicit_reference_attachment(self):
        msg = made("Darken the sky")
        msg["parts"][0]["recipe"]["had_reference"] = True
        for source in (msg, direct("Darken the sky", reference="/previous.png")):
            with self.assertRaisesRegex(ValueError, "reference"):
                resolve("try again", [source])
            self.assertEqual(resolve("try again", [source], has_reference=True), "Darken the sky")

    def test_verified_settings_do_not_erase_the_previous_subject(self):
        change = {"role": "user", "parts": [{"type": "text", "text": "Change canvas"}]}
        tool = {"type": "tool", "name": "wi_image_settings", "status": "completed", "settings": {"size": "wide"}}
        events = [made("Sea"), change, {"role": "assistant", "parts": [tool]}]
        self.assertEqual(resolve("try again with more mist", events), "Sea\nmore mist")
        for broken in ([dict(tool, status="error")], [dict(tool, settings=None)], [tool, dict(tool, name="wi_work")]):
            with self.assertRaises(ValueError):
                resolve("try again", events[:-1] + [{"role": "assistant", "parts": broken}])

    def test_fresh_prompts_are_preserved(self):
        for text in ('A sign saying "try again"', "Retry button for a mobile app", "Another mountain range",
                     "Again and again", "Blue fox, no orange or green", "Try again tomorrow sign"):
            with self.subTest(text=text):
                self.assertEqual(resolve(text, [made("Sea")]), text)
