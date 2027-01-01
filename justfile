test:
    python3 -m unittest discover -s scripts
    bun test pi

check:
    nix flake check

build:
    nix build
