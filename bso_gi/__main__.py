"""BsoGI 命令行入口：python -m bso_gi"""
import sys

from .cli import main

if __name__ == "__main__":
    sys.exit(main())
