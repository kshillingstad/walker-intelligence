"""wi release: free the discrete GPU now. Stops running asks, the assistant engine, a picture being made and a ComfyUI server, and unloads every model Ollama holds. Absent services are fine."""
import argparse

from wi import asks, config, engine, image, render
from wi.result import OK, WiError, emit, envelope


def release(env=None):
    cfg, done = config.load(env), []
    if ended := asks.stop(None, env):       # background work first: an agent left running would load the model again
        done.append({"what": "asks", "name": "asks", "message": f"Stopped {len(ended)} ask" + ("" if len(ended) == 1 else "s")})
    from wi import work
    if ended := work.stop(env):             # a sandboxed run on the local model holds the card as long as it thinks
        done.append({"what": "work", "name": "work", "message": f"Stopped {ended} work run" + ("" if ended == 1 else "s")})
    if engine.stop(env):                    # the assistant's server: ends every conversation's work and frees its port
        done.append({"what": "engine", "name": "engine", "message": "Stopped the assistant engine"})
    if cfg["image_backend"] == "runner" and image.stop_runner(cfg, env):       # it holds memory only while a picture is made
        done.append({"what": "image", "name": "image", "message": "Stopped the image being made"})
    try:                                    # the image runner exits after each picture, so only a ComfyUI server is stopped
        answering = cfg["image_backend"] == "comfyui" and image.status(env)["state"] == "ready"
        if cfg["image_backend"] == "comfyui" and (answering or cfg["comfyui_stop"]):
            image.stop(env) if cfg["comfyui_stop"] else image.free(env)
            if answering:
                done.append({"what": "comfyui", "name": "ComfyUI",
                             "message": "Stopped ComfyUI" if cfg["comfyui_stop"] else "Freed ComfyUI's models"})
    except WiError as e:
        done.append({"what": "comfyui", "name": "ComfyUI", "message": "Could not stop ComfyUI: " + render.clean(e.message, True)})
    done += [{"what": "ollama", "name": n, "message": "Unloaded " + render.clean(n, True)} for n in image.unload_ollama(cfg)]
    return done


def run(argv, prog="release"):
    p = argparse.ArgumentParser(prog="wi release", description=__doc__)
    p.add_argument("--json", action="store_true")
    args = p.parse_args(argv)
    done = release()
    emit(envelope("release", {"released": done}), args.json, "\n".join(d["message"] for d in done) or "Nothing was loaded")
    return OK
