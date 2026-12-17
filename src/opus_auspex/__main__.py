"""Permite `python -m opus_auspex`, que es como invoca el plan por fases.

`pyproject.toml` también declara el ejecutable `opus-auspex`; este archivo existe
para que el comando funcione sin instalar el paquete, con `PYTHONPATH=src`.
"""

from __future__ import annotations

import sys

from .cli import main

if __name__ == "__main__":
    sys.exit(main())
