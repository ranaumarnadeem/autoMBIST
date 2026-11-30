{
  description = "autombist: MBIST wrapper generator + cocotb/Verilator verification toolchain";

  inputs = {
    # Pin to a channel that ships the tool versions autombist actually needs:
    #   iverilog 13.0   (the march-1r1w/march-2rw RTL passes unpacked arrays
    #                    through module ports -- a feature only in iverilog 13.x;
    #                    the 12.0 release the CI runners' apt ships cannot compile it)
    #   verilator 5.048 (>= 5.020 for --binary/--timing + queues/foreach/final;
    #                    STRUCTSEL-safe)
    #   yosys 0.62
    #   python3Packages.cocotb 2.0.1 (cocotb 2.x bundles cocotb_tools in-wheel)
    # flake.lock pins the exact commit so CI and local dev get the identical closure.
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-26.05";
    flake-utils.url = "github:numtide/flake-utils";

    # warptap, the optional dependency behind `autombist wrap-test-access` (JTAG/IJTAG
    # test-access insertion, ICL, BSDL, PDL). Only its source is wanted, not a flake
    # output: pinned to a release tag (0.0.5; autoMBIST needs 0.0.4 or later, whose
    # STIL compares TDO before the rising TCK edge, where 0.0.3 compared after it), and
    # flake.lock fixes the exact commit, so the devShell (and so CI) runs the
    # wrap-test-access, BSDL and IDCODE code instead of skipping it. Move it with
    # `nix flake lock --update-input warptap`.
    warptap = {
      url = "github:ranaumarnadeem/warptap/v0.0.5";
      flake = false;
    };

    # Semi-ATE-STIL, the independent IEEE 1450 parser the STIL test checks
    # `--emit-stil`'s output with. Dev shell only (see semiAteStil below).
    semi-ate-stil = {
      url = "github:Semi-ATE/STIL/0.3.2";
      flake = false;
    };
  };

  outputs = { self, nixpkgs, flake-utils, warptap, semi-ate-stil }:
    flake-utils.lib.eachDefaultSystem (system:
      let
        pkgs = nixpkgs.legacyPackages.${system};
        isDarwin = pkgs.stdenv.hostPlatform.isDarwin;

        # cocotb 2.0.1 supports Python up to 3.13; pin 3.11 explicitly rather
        # than a bare python3 that could resolve to >= 3.14 (where the nixpkgs
        # cocotb package is disabled).
        #
        # On macOS, nixpkgs marks cocotb broken (`broken = isDarwin`, no reason
        # given), though cocotb's own CI tests macOS with Icarus and Verilator.
        # Lift that, and skip cocotb's own test suite there; this project's
        # suite, run by the macOS CI job, is what checks it. Linux keeps the
        # unmodified package, so its closure still comes from the binary cache.
        python =
          if isDarwin then
            pkgs.python311.override {
              self = python;
              packageOverrides = pyself: pysuper: {
                cocotb = pysuper.cocotb.overridePythonAttrs (old: {
                  doCheck = false;
                  meta = old.meta // { broken = false; };
                });
              };
            }
          else
            pkgs.python311;

        # Verilator's generated C++ is compiled with the compiler that built
        # Verilator: gcc on Linux, the stdenv's clang on macOS (pkgs.gcc there
        # would put gcc 15 beside it).
        cxx = if isDarwin then pkgs.stdenv.cc else pkgs.gcc;

        # Verilator 5.048 does not build on macOS 26 in this nixpkgs release (Hydra's
        # aarch64-darwin builds all fail): its src/flexfix rewrites the lexer's
        # LexerInput/LexerOutput to size_t on macOS 26+, for Apple's own flex,
        # but nixpkgs' flex declares them with int. nixpkgs master turns that
        # rewrite off on darwin (2b396535ad, "verilator: fix build on darwin");
        # the same one line here keeps Verilator at 5.048 on both platforms.
        verilator =
          if isDarwin then
            pkgs.verilator.overrideAttrs (old: {
              postPatch = old.postPatch + ''
                substituteInPlace src/flexfix \
                  --replace-fail 'if platform.system() == "Darwin":' 'if False:'
              '';
            })
          else
            pkgs.verilator;

        # warptap, built from the pinned source above, so the packaged CLI has
        # `wrap-test-access` too and not only the dev shell. It has no Python
        # dependencies; its RTL templates ship as package data. `version` is
        # metadata only: the code reads warptap.__version__ from the source.
        warptapPkg = python.pkgs.buildPythonPackage {
          pname = "warptap";
          version = "0.0.5";
          src = warptap;
          format = "pyproject";
          nativeBuildInputs = [ python.pkgs.setuptools ];
          doCheck = false;
          pythonImportsCheck = [ "warptap" ];
        };

        # Semi-ATE-STIL, an IEEE 1450 parser independent of warptap, so the
        # dev shell (and so CI) checks the STIL `wrap-test-access --emit-stil`
        # writes instead of skipping that test. Test-only: it is GPLv2 and is
        # not part of the autombist package. Its own tests need data outside
        # the package, so they are skipped here.
        semiAteStil = python.pkgs.buildPythonPackage {
          pname = "semi-ate-stil";
          version = "0.3.2";
          src = semi-ate-stil;
          format = "setuptools";
          propagatedBuildInputs = [ python.pkgs.lark ];
          doCheck = false;
          pythonImportsCheck = [ "Semi_ATE.STIL.parsers.STILParser" ];
        };

        pythonEnv = python.withPackages (ps: with ps; [
          cocotb        # 2.x -- provides cocotb_tools/cocotb-config in the same wheel
          pytest
          pytest-cov
          typer
          jinja2
          pyyaml
          semiAteStil   # the independent STIL parse in tests/integration/test_stil_e2e.py
          tkinter       # stdlib Tcl binding for `autombist shell` (Workstream C-D);
                         # import-guarded everywhere else, so its absence never
                         # breaks the rest of the CLI (see src/autombist/tcl_shell.py)
        ]);

        # `nix run github:ranaumarnadeem/autoMBIST` -- the CLI itself, as
        # opposed to devShells.default which gives you a shell to hack in.
        # The EDA tools are wrapped onto PATH rather than left to the caller:
        # `autombist test`/`simulate`/`run` shell out to verilator, iverilog,
        # yosys and make, so an unwrapped binary would install cleanly and then
        # fail at the first real command.

        autombist = python.pkgs.buildPythonApplication {
          pname = "autombist";
          version = "0.7.0";
          src = ./.;
          format = "pyproject";

          nativeBuildInputs = [ python.pkgs.hatchling pkgs.makeWrapper ];
          propagatedBuildInputs = with python.pkgs; [
            jinja2
            pyyaml
            typer
            cocotb        # 2.x bundles cocotb_tools in the same wheel
            warptapPkg    # `autombist wrap-test-access` (JTAG/IJTAG, ICL, BSDL, STIL)
            tkinter       # `autombist shell`; import-guarded in tcl_shell.py,
                          # so omitting it only silently disables that one
                          # command -- which `doctor` reported as MISSING under
                          # `nix run` before this was added.
          ];

          # nixpkgs has no separate cocotb-tools attribute -- cocotb 2.x ships
          # cocotb_tools itself (same reasoning as the devShell above), so the
          # metadata pin has nothing to resolve against.
          pythonRelaxDeps = [ "cocotb-tools" ];
          pythonRemoveDeps = [ "cocotb-tools" ];

          # The test suite needs verilator and a writable cache; it runs in CI
          # via `nix develop`, not as part of building the package.
          doCheck = false;
          pythonImportsCheck = [ "autombist" ];

          postFixup = ''
            wrapProgram $out/bin/autombist               --prefix PATH : ${pkgs.lib.makeBinPath [
                verilator pkgs.iverilog pkgs.yosys pkgs.gnumake cxx
              ]}
          '';

          meta = {
            description = "MBIST wrapper and fault-flow generator";
            homepage = "https://github.com/ranaumarnadeem/autoMBIST";
            license = pkgs.lib.licenses.asl20;
            mainProgram = "autombist";
          };
        };
      in
      {
        packages.default = autombist;
        packages.autombist = autombist;

        apps.default = {
          type = "app";
          program = "${autombist}/bin/autombist";
        };

        devShells.default = pkgs.mkShell {
          packages = [
            pythonEnv
            verilator
            pkgs.iverilog
            pkgs.yosys
            pkgs.gnumake   # runner.py drives cocotb's Makefile.sim via `make`
            cxx            # verilator emits C++ that must be compiled
            pkgs.ccache    # verilated.mk reads $OBJCACHE, empty by default (see below)
            # UrJTAG: an independent BSDL parser for tests/integration/test_bsdl_e2e.py.
            # nixpkgs builds it for Linux only; on macOS those tests skip.
          ] ++ pkgs.lib.optionals (!isDarwin) [ pkgs.urjtag ] ++ [
            # The `autombist` command the docs use, run from this checkout's
            # src/ (on PYTHONPATH, below) so edits take effect without a rebuild.
            (pkgs.writeShellScriptBin "autombist" ''exec python -m autombist "$@"'')
          ];

          # Resolve `import autombist` from the source tree (mirrors the
          # PYTHONPATH the hardware Makefile already sets) so no editable pip
          # install is needed; runner.py then drives the cocotb Makefile with
          # PYTHON_BIN=sys.executable = this env's python (which has cocotb).
          #
          # OBJCACHE=ccache: verilator --binary's generated verilated.mk calls
          # `$(OBJCACHE) $(CXX) ... -c -o $@ $<` for every compile step
          # (verilated.mk:269ff) -- OBJCACHE is verilator's own, built-in hook
          # for exactly this, empty (a no-op prefix) by default. This is a
          # different, complementary layer from algo_engine.py's own
          # AUTOMBIST_ENGINE_CACHE: that one skips calling verilator AT ALL on
          # an exact content-hash match; ccache still helps on a hash MISS
          # (e.g. a different memory geometry) wherever a shared translation
          # unit -- verilator's own runtime library sources, not this
          # project's per-design generated code -- compiles identically
          # regardless of which design triggered the build. Verified locally
          # against this project's real fault_ram.sv/march_engine.sv: a
          # from-scratch rebuild of identical sources went from 4/4 ccache
          # misses (cold) to 4/4 hits (warm). CCACHE_DIR is left at ccache's
          # own default ($XDG_CACHE_HOME/ccache, ~/.cache/ccache) rather than
          # pinned here, so CI's cache step (test.yml) and local dev share the
          # same convention with nothing to keep in sync.
          #
          # Linux only. On macOS the compiler is clang, and verilated.mk's own
          # CCACHE_SLOPPINESS=pch_defines,time_macros lets ccache cache its
          # precompiled header (Vmarch_engine__pch.h.fast.gch). A clang PCH
          # records the absolute path of the header it was built from, so a
          # cache hit in any other build directory fails once the first one is
          # gone ("could not find file ... referenced by AST file") -- which
          # every engine build does, from a temporary directory. gcc's PCH does
          # not check that path.
          #
          # warptap is resolved the same way, from its pinned source (the `warptap`
          # input above) rather than packaged: it has no dependencies of its own, and
          # its RTL templates sit next to its modules in that tree. It needs yosys and
          # iverilog on PATH, which this shell already provides.
          shellHook = ''
            export PYTHONPATH="$PWD/src:${warptap}/src''${PYTHONPATH:+:$PYTHONPATH}"
            ${pkgs.lib.optionalString (!isDarwin) "export OBJCACHE=ccache"}
            echo "autombist toolchain:"
            echo "  verilator $(verilator --version 2>/dev/null | head -1)"
            echo "  $(iverilog -V 2>/dev/null | head -1)"
            echo "  yosys $(yosys --version 2>/dev/null | head -1)"
            echo "  cocotb $(python -c 'import cocotb; print(cocotb.__version__)' 2>/dev/null)"
            echo "  warptap $(python -c 'import warptap; print(warptap.__version__)' 2>/dev/null)"
            echo "  ccache $(ccache --version 2>/dev/null | head -1)"
          '';
        };
      });
}
