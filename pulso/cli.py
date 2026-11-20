"""Comandos de administración.

    python -m pulso.cli hash-clave        # genera PULSO_ADMIN_PASSWORD_HASH (pide la contraseña)
    python -m pulso.cli cargar-catalogo   # aplica los archivos TOML del catálogo a la base
"""
from __future__ import annotations

import argparse
import getpass
import os
import sys


def main() -> None:
    ap = argparse.ArgumentParser(prog="pulso")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("hash-clave")
    sub.add_parser("cargar-catalogo")
    a = ap.parse_args()
    if a.cmd == "hash-clave":
        from .web.admin import hash_password

        pw = os.environ.get("PULSO_CLI_PASSWORD") or getpass.getpass("Contraseña del panel (mín. 12 caracteres): ")
        if len(pw) < 12:
            sys.exit("Use al menos 12 caracteres.")
        print(hash_password(pw))
    elif a.cmd == "cargar-catalogo":
        from . import catalog
        from .config import get_settings
        from .db import create_all, session_scope

        create_all()
        with session_scope() as s:
            print(catalog.sync(s, get_settings().catalog_path))


if __name__ == "__main__":
    main()
