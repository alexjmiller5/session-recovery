self:
{ config, lib, pkgs, ... }:
let
  cfg = config.services.session-recovery;
  package = self.packages.${pkgs.stdenv.hostPlatform.system}.default;
  jobs = {
    backup = { args = [ "backup" ]; schedule = { StartInterval = cfg.interval; RunAtLoad = true; }; };
    check = { args = [ "check" "--scheduled" ]; schedule.StartCalendarInterval = { Weekday = 0; Hour = 4; Minute = 15; }; };
    maintenance = { args = [ "maintenance" "--apply" ]; schedule.StartCalendarInterval = { Weekday = 0; Hour = 6; Minute = 15; }; };
    drill = { args = [ "drill" "--scheduled" ]; schedule.StartCalendarInterval = { Day = 1; Hour = 4; Minute = 45; }; };
  };
in {
  options.services.session-recovery = {
    enable = lib.mkEnableOption "encrypted offsite native session recovery";
    interval = lib.mkOption { type = lib.types.ints.positive; default = 300; };
    configFile = lib.mkOption {
      type = lib.types.str;
      default = "${config.xdg.configHome}/session-recovery/config.json";
      description = "User-managed configuration created through session-recovery config.";
    };
    environment = lib.mkOption { type = lib.types.attrsOf lib.types.str; default = { }; };
  };
  config = lib.mkIf cfg.enable {
    home.packages = [ package ];
    launchd.agents = lib.mapAttrs' (name: job: lib.nameValuePair "session-recovery-${name}" {
      enable = true;
      config = {
        Label = "org.session-recovery.${name}";
        ProgramArguments = [ "${package}/bin/session-recovery" "--config" cfg.configFile ] ++ job.args;
        EnvironmentVariables = {
          PATH = "${config.home.profileDirectory}/bin:/run/current-system/sw/bin:/usr/bin:/bin";
        } // cfg.environment;
        # Background throttles disk reads, which stretched a backup from minutes to hours.
        ProcessType = "Standard";
        Nice = 10;
        StandardOutPath = "${config.home.homeDirectory}/Library/Logs/session-recovery-${name}.log";
        StandardErrorPath = "${config.home.homeDirectory}/Library/Logs/session-recovery-${name}.log";
      } // job.schedule;
    }) jobs;
  };
}
