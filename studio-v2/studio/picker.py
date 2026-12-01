"""Abre o seletor nativo fora da thread do servidor local."""
import json
import tkinter as tk
from tkinter import filedialog


def main():
    root = tk.Tk()
    root.withdraw()
    try:
        root.attributes("-topmost", True)
        path = filedialog.askopenfilename(
            parent=root,
            title="Abrir gameplay no GTA Cut Studio",
            filetypes=[
                ("Vídeos", "*.mp4 *.mkv *.mov *.webm *.avi *.m4v *.ts *.mts *.m2ts *.wmv *.flv *.mpeg *.mpg"),
                ("Todos os arquivos", "*"),
            ],
        )
        print(json.dumps(path))
    finally:
        root.destroy()


if __name__ == "__main__":
    main()
