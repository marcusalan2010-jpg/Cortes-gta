"""Inicialização do Studio com serviços restritos a este computador."""
import argparse
import importlib.util
import logging
import os
import shutil
import webbrowser
from pathlib import Path

from .projects import default_directory
from .server import LocalServer, Studio


def find_tool(parser, name, configured_path):
    suffix = ".exe" if os.name == "nt" else ""
    bundled = Path(__file__).resolve().parent.parent / "ffmpeg" / "bin" / (name + suffix)
    executable = (
        shutil.which(configured_path) if configured_path
        else str(bundled) if bundled.is_file() else shutil.which(name)
    )
    if not executable:
        parser.error(f"{name} não encontrado. Adicione o FFmpeg ao PATH ou à pasta ffmpeg/bin.")
    return os.path.abspath(executable)


def main():
    parser = argparse.ArgumentParser(prog="GTA Cut Studio 2.0")
    parser.add_argument("--port", type=int, default=0, help="Porta local (0 escolhe uma porta livre).")
    parser.add_argument("--data-dir", type=Path, help="Pasta de dados dos projetos.")
    parser.add_argument("--model-dir", type=Path, help="Pasta do modelo local de transcrição.")
    parser.add_argument("--ffmpeg", help="Caminho para o executável FFmpeg.")
    parser.add_argument("--ffprobe", help="Caminho para o executável FFprobe.")
    parser.add_argument("--no-browser", action="store_true", help="Não abre o navegador ao iniciar.")
    parser.add_argument("--no-native-picker", action="store_true", help="Desativa o seletor nativo.")
    parser.add_argument("--cpu", action="store_true", help="Usa apenas a CPU na exportação.")
    parser.add_argument("--verbose", action="store_true", help="Exibe detalhes de diagnóstico.")
    options = parser.parse_args()

    logging.basicConfig(level=logging.DEBUG if options.verbose else logging.WARNING)
    ffmpeg = find_tool(parser, "ffmpeg", options.ffmpeg)
    ffprobe = find_tool(parser, "ffprobe", options.ffprobe)
    directory = (options.data_dir or default_directory()).expanduser().resolve()
    model_dir = (options.model_dir or directory / "models" / "whisper-base").expanduser().resolve()
    native = (
        not options.no_native_picker and importlib.util.find_spec("tkinter") is not None
        and (os.name == "nt" or bool(os.getenv("DISPLAY") or os.getenv("WAYLAND_DISPLAY")))
    )
    app = Studio(
        directory=directory, ffmpeg=ffmpeg, ffprobe=ffprobe, model_dir=model_dir,
        native_picker=native, prefer_gpu=not options.cpu,
    )
    try:
        with LocalServer(("127.0.0.1", options.port), app) as server:
            url = server.origin + "/"
            print(f"GTA Cut Studio 2.0 — {url}", flush=True)
            if not options.no_browser:
                webbrowser.open(url)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                print("\nEncerrando o GTA Cut Studio…", flush=True)
    finally:
        app.close()


if __name__ == "__main__":
    main()
