# The optional one-shot sd-cli. The 26.05 sd-cli predates FLUX 3 support.
{
  lib,
  stdenv,
  stdenvNoCC,
  fetchurl,
  unzip,
  patchelf,
  addDriverRunpath,
  cudaPackages_12,
}: let
  rev = "400a530";
in
  stdenvNoCC.mkDerivation (final: {
    pname = "wi-image-cuda";
    version = "master-1352-${rev}";
    src = fetchurl {
      url = "https://github.com/leejet/stable-diffusion.cpp/releases/download/${final.version}/sd-master-${rev}-bin-Linux-Ubuntu-24.04-x86_64-cuda12.zip";
      hash = "sha256-Nx3lignN4lRpdxeW6Nf91J2B2QK9jHIux78RCqKrtO8=";
    };
    nativeBuildInputs = [unzip patchelf];
    dontUnpack = true;
    dontConfigure = true;
    dontBuild = true;
    dontStrip = true;
    dontPatchELF = true;
    installPhase = let
      libs = lib.makeLibraryPath [
        stdenv.cc.cc
        cudaPackages_12.cuda_cudart
        cudaPackages_12.libcublas
        addDriverRunpath.driverLink
      ];
    in ''
      runHook preInstall
      # GGML discovers backend plugins next to the executable. Omit sd-server,
      # launch scripts and the redundant copies of CUDA and libgomp.
      mkdir -p "$out/bin" "$out/libexec" "$out/share/licenses/wi-image-cuda"
      unzip -q "$src" sd-cli 'libggml*.so*' libstable-diffusion.so -d "$out/libexec"
      unzip -q "$src" '*.txt' -d "$out/share/licenses/wi-image-cuda"
      cd "$out/libexec"
      patchelf --set-interpreter "${stdenv.cc.bintools.dynamicLinker}" sd-cli
      for file in sd-cli *.so*; do
        if [[ ! -L "$file" ]]; then
          patchelf --set-rpath '$ORIGIN:${libs}' "$file"
        fi
      done
      ln -s ../libexec/sd-cli "$out/bin/sd-cli"
      runHook postInstall
    '';
    # Nix builders can exercise the CLI without access to a graphics device.
    doInstallCheck = true;
    installCheckPhase = ''
      test -f "$out/libexec/libggml-cuda.so"
      export LD_LIBRARY_PATH=${lib.getOutput "stubs" cudaPackages_12.cuda_cudart}/lib/stubs
      "$out/bin/sd-cli" --version 2>&1 | grep -F "commit ${rev}"
      "$out/bin/sd-cli" --help 2>&1 | grep -F -- '--disable-image-metadata'
    '';

    meta = {
      description = "Stable Diffusion CLI for local image generation on NVIDIA GPUs";
      homepage = "https://github.com/leejet/stable-diffusion.cpp";
      license = lib.licenses.mit;
      sourceProvenance = [lib.sourceTypes.binaryNativeCode];
      mainProgram = "sd-cli";
      platforms = ["x86_64-linux"];
    };
  })
