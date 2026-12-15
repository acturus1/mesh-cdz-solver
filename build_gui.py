#!/usr/bin/env python3
"""Собрать графическое приложение ЦДЗ МЭШ через PyInstaller."""

from __future__ import annotations

import argparse
import importlib.util
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Собрать единый файл приложения cdz_gui.py."
    )
    parser.add_argument(
        "--onedir",
        action="store_true",
        help="собрать папку с файлами вместо одного exe",
    )
    parser.add_argument(
        "--console",
        action="store_true",
        help="оставить консольное окно для отладки",
    )
    parser.add_argument(
        "--keep-build",
        action="store_true",
        help="не очищать промежуточный каталог build/",
    )
    args = parser.parse_args()

    if importlib.util.find_spec("PyInstaller") is None:
        print(
            "PyInstaller не установлен.\n"
            "Установи зависимости сборки:\n"
            "  pip install -r requirements-build.txt"
        )
        return 1

    command = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--name",
        "CDZ-Mesh",
    ]
    if not args.keep_build:
        command.append("--clean")
    command.append("--onedir" if args.onedir else "--onefile")
    if not args.console and sys.platform in {"win32", "darwin"}:
        command.append("--windowed")
    command.append(str(ROOT / "cdz_gui.py"))

    print("Сборка:")
    print("  " + " ".join(command))
    code = subprocess.call(command, cwd=ROOT)
    if code != 0:
        print(f"PyInstaller завершился с кодом {code}.")
        return code

    print("\nГотово. Результат лежит в:")
    print(f"  {ROOT / 'dist'}")
    print(
        "\nЭто самостоятельный файл: Python и .env рядом не нужны.\n"
        "При первом запуске приложение само откроет «Настройки» —\n"
        "вставь MESH_TOKEN (и MESH_REFRESH_TOKEN для автообновления).\n"
        "Файл .env и папки answers/, attempts/, logs/ появятся рядом."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
