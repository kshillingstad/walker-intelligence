# Example for a Raphael integrated Radeon. Change both selectors for other chips.
import ./igpu.nix {
  driver = "radeon";
  pciId = "1002:164e";
  deviceMatch = "RAPHAEL";
}
