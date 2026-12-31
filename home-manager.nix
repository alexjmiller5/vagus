{ config, lib, pkgs, ... }:

let
  cfg = config.services.vagus;
  settings = cfg.environment // { VAGUS_STATE_DIR = cfg.stateDir; };
  executable = pkgs.symlinkJoin {
    name = "vagus-configured";
    paths = [ cfg.package ];
    nativeBuildInputs = [ pkgs.makeWrapper ];
    postBuild = ''
      wrapProgram "$out/bin/vagus" ${lib.escapeShellArgs (lib.flatten
        (lib.mapAttrsToList (key: value: [ "--set-default" key value ]) settings))}
    '';
    meta.mainProgram = "vagus";
  };
in {
  options.services.vagus = {
    enable = lib.mkEnableOption "the Vagus CLI and login worker";
    package = lib.mkOption {
      type = lib.types.package;
      default = pkgs.callPackage ./package.nix { };
      description = "Vagus package to install.";
    };
    stateDir = lib.mkOption {
      type = lib.types.str;
      default = "${config.xdg.stateHome}/vagus";
      description = "Directory for durable wake records.";
    };
    environment = lib.mkOption {
      type = lib.types.attrsOf lib.types.str;
      default = { };
      description = "Nonsecret defaults for the interactive CLI and login worker.";
    };
    launchdLabel = lib.mkOption {
      type = lib.types.str;
      default = "org.vagus.worker";
      description = "Label for the macOS login worker.";
    };
    piExtension = lib.mkOption {
      type = lib.types.str;
      readOnly = true;
      default = "${cfg.package}/share/vagus/pi/vagus.ts";
      description = "Path of the Pi extension, for the module that links Pi's extensions.";
    };
  };

  config = lib.mkIf cfg.enable (lib.mkMerge [
    { home.packages = [ executable ]; }
    (lib.mkIf pkgs.stdenv.hostPlatform.isDarwin {
      launchd.agents.vagus = {
        enable = true;
        config = {
          Label = cfg.launchdLabel;
          ProgramArguments = [ (lib.getExe executable) "worker" ];
          RunAtLoad = true;
          KeepAlive = true;
          ThrottleInterval = 10;
          StandardErrorPath = "${config.home.homeDirectory}/Library/Logs/vagus.log";
        };
      };
    })
  ]);
}
