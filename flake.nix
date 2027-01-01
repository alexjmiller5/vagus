{
  description = "Durable wakes and time rules for coding agents";
  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixpkgs-unstable";

  outputs = { self, nixpkgs, ... }:
    let
      systems = [ "aarch64-darwin" "x86_64-darwin" "aarch64-linux" "x86_64-linux" ];
      eachSystem = nixpkgs.lib.genAttrs systems;
    in {
      packages = eachSystem (system: {
        default = nixpkgs.legacyPackages.${system}.callPackage ./package.nix { };
      });
      homeManagerModules.default = import ./home-manager.nix;
      checks = eachSystem (system:
        let pkgs = nixpkgs.legacyPackages.${system}; in {
          tests = pkgs.runCommand "vagus-tests" { nativeBuildInputs = [ pkgs.python3 ]; } ''
            export PYTHONDONTWRITEBYTECODE=1
            ${pkgs.lib.optionalString pkgs.stdenv.hostPlatform.isDarwin ''export TMPDIR="$PWD"''}
            python3 -m unittest discover -s ${./scripts}
            ${self.packages.${system}.default}/bin/vagus --help >/dev/null
            test -f ${self.packages.${system}.default}/share/vagus/pi/vagus.ts
            touch "$out"
          '';
        });
    };
}
