{
  description = "Encrypted native agent session recovery";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixpkgs-unstable";

    pyproject-nix = {
      url = "github:pyproject-nix/pyproject.nix";
      inputs.nixpkgs.follows = "nixpkgs";
    };
    uv2nix = {
      url = "github:pyproject-nix/uv2nix";
      inputs.pyproject-nix.follows = "pyproject-nix";
      inputs.nixpkgs.follows = "nixpkgs";
    };
    pyproject-build-systems = {
      url = "github:pyproject-nix/build-system-pkgs";
      inputs.pyproject-nix.follows = "pyproject-nix";
      inputs.uv2nix.follows = "uv2nix";
      inputs.nixpkgs.follows = "nixpkgs";
    };
  };

  outputs = { self, nixpkgs, uv2nix, pyproject-nix, pyproject-build-systems }:
    let
      inherit (nixpkgs) lib;
      systems = [ "aarch64-darwin" "x86_64-darwin" "aarch64-linux" "x86_64-linux" ];
      forAllSystems = f: lib.genAttrs systems (system: f nixpkgs.legacyPackages.${system});

      # Load the uv workspace (pyproject.toml + uv.lock) and build an overlay of
      # all locked dependencies. Prefer prebuilt wheels (matters on darwin).
      workspace = uv2nix.lib.workspace.loadWorkspace { workspaceRoot = ./.; };
      overlay = workspace.mkPyprojectOverlay { sourcePreference = "wheel"; };

      # Per-package build fixups go here if a dep doesn't build cleanly.
      pyprojectOverrides = _final: _prev: { };

      mkPythonSet = pkgs:
        (pkgs.callPackage pyproject-nix.build.packages { python = pkgs.python313; }).overrideScope (
          lib.composeManyExtensions [
            pyproject-build-systems.overlays.default
            overlay
            pyprojectOverrides
          ]
        );
    in
    {
      # The job as a self-contained venv in the store - the mini runs THIS
      # (via the darwin module), never a repo checkout, never `uv sync`. Tools
      # it shells out to come from nixpkgs here (wrap PATH), never from brew.
      packages = forAllSystems (pkgs: {
        default = let
          env = (mkPythonSet pkgs).mkVirtualEnv "session-recovery-env" workspace.deps.default;
          bin = name: pkgs.writeShellApplication {
            inherit name;
            runtimeInputs = [ pkgs.restic pkgs.zstd pkgs.git ];
            text = ''exec ${env}/bin/${name} "$@"'';
          };
        in pkgs.symlinkJoin {
          name = "session-recovery";
          paths = map bin [ "session-recovery" "claude-to-codex" "codex-to-claude" ];
        };
      });

      homeModules.default = import ./nix/home-manager.nix self;

      checks = forAllSystems (pkgs: {
        cli = pkgs.runCommand "session-recovery-cli" { } ''
          ${self.packages.${pkgs.stdenv.hostPlatform.system}.default}/bin/session-recovery --help
          ${self.packages.${pkgs.stdenv.hostPlatform.system}.default}/bin/claude-to-codex --help
          ${self.packages.${pkgs.stdenv.hostPlatform.system}.default}/bin/codex-to-claude --help
          touch $out
        '';
      });

      devShells = forAllSystems (pkgs: {
        default = pkgs.mkShell {
          packages = [ pkgs.uv pkgs.ruff pkgs.just pkgs.python313 pkgs.restic pkgs.zstd ];
        };
      });

      formatter = forAllSystems (pkgs: pkgs.nixpkgs-fmt);
    };
}
