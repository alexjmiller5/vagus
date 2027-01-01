{ lib, python3, stdenvNoCC, makeWrapper }:

stdenvNoCC.mkDerivation {
  pname = "vagus";
  version = "0";
  src = lib.fileset.toSource {
    root = ./.;
    fileset = lib.fileset.unions [ ./scripts/vagus ./pi/vagus.ts ];
  };
  nativeBuildInputs = [ makeWrapper ];
  installPhase = ''
    runHook preInstall
    share=$out/share/vagus
    mkdir -p $out/bin $share/pi
    cp scripts/vagus $share/
    cp pi/vagus.ts $share/pi/
    makeWrapper ${lib.getExe python3} $out/bin/vagus --add-flags $share/vagus
    runHook postInstall
  '';
  meta = {
    description = "Durable wakes and time rules for coding agents";
    platforms = lib.platforms.unix;
    mainProgram = "vagus";
  };
}
