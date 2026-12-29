# Example for Intel UHD Graphics 770 (Alder Lake-S). Verify both selectors locally.
import ./igpu.nix {
  driver = "intel";
  pciId = "8086:4680";
  deviceMatch = "UHD Graphics 770|Alder Lake-S";
}
