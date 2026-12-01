# GTA Cut Studio 2.0

Editor local de cortes verticais de gameplay. Abra uma gravação, revise as sugestões, ajuste o enquadramento e as legendas e exporte o vídeo pronto para publicar. A versão 1.0 continua disponível na raiz do repositório.

## Iniciar no Windows

1. Instale o Python **3.11 ou 3.12 de 64 bits**, com o inicializador `py` ou com a opção de adicionar o Python ao PATH. [Python para Windows](https://www.python.org/downloads/windows/)
2. Baixe uma compilação completa de **FFmpeg** para Windows de 64 bits, com `libx264` e `libass`. Extraia `ffmpeg.exe` e `ffprobe.exe` para a pasta `ffmpeg\bin` dentro de `studio-v2`, ou deixe ambos disponíveis no PATH. Para uma compilação que usa DLLs, mantenha-as na pasta `bin` junto dos executáveis. [Distribuições indicadas pelo FFmpeg](https://ffmpeg.org/download.html#build-windows)
3. Abra **Iniciar GTA Cut Studio.cmd**. O editor abre no navegador padrão e atende apenas neste computador. Mantenha a janela de terminal aberta durante a edição. Use **Ctrl+C** nela para encerrar o editor depois de salvar e terminar a exportação.

O editor usa os arquivos do computador e funciona sem conta, assinatura ou marca-d'água. Use Edge ou Chrome para reproduzir as prévias MP4.

## Editar um corte

1. Selecione a gravação. O seletor nativo abre o arquivo onde ele já está. A opção de arrastar ou selecionar pelo navegador pode criar uma cópia local.
2. Analise a gravação. O editor combina mudanças de movimento e áudio para encontrar trechos de destaque. Cada sugestão inclui tempo antes e depois do pico para preservar a preparação e o desfecho. Reveja a seleção, especialmente em cenas com conversas, ruído forte ou cortes abruptos de câmera.
3. Selecione uma sugestão ou crie um corte manual. Ajuste o início e o fim na linha do tempo ou nos campos de tempo. Ajuste a posição do quadro vertical para manter a ação visível.
4. Adicione legendas, importe um arquivo **SRT** ou gere uma transcrição local. Confira o texto e ajuste a entrada e a saída de cada fala. Os tempos das legendas são relativos ao início do corte.
5. Gere a prévia e confira o começo, a ação, o desfecho e a posição do texto. Exporte o corte em **MP4, 1080 × 1920**, com vídeo H.264 e áudio AAC quando houver áudio na gravação.
6. Salve o projeto para retomar a edição. No Windows, os projetos são guardados em `%LOCALAPPDATA%\GTA Cut Studio 2.0`. Se mover a gravação original, indique sua nova localização ao reabrir o projeto. Para backup, guarde a pasta dos projetos e os vídeos de origem.

## Transcrição automática opcional

Abra **Instalar legendas locais.cmd** com conexão à internet. O script instala o transcritor em `.venv` dentro do editor e baixa o modelo multilíngue Whisper Base, de cerca de 148 MB. Feche e reabra o editor para ativar a transcrição. A leitura do áudio e a geração das legendas ocorrem no próprio computador. Legendas manuais e importação de SRT ficam disponíveis na instalação básica. [Arquivos do modelo](https://huggingface.co/Systran/faster-whisper-base/tree/main)

Se já tiver os arquivos do modelo CTranslate2, mantenha `config.json`, `model.bin`, `tokenizer.json` e `vocabulary.txt` na pasta `%LOCALAPPDATA%\GTA Cut Studio 2.0\models\whisper-base`. O pacote Python listado em `scripts/requirements-legendas.txt` também precisa estar instalado no Python usado pelo editor.

## Desempenho

O processamento foi desenhado para um Core i5 de 13ª geração com 8 GB de RAM e RTX 3050. A análise trabalha com amostras em baixa resolução, e a fila executa uma tarefa pesada por vez. A prévia renderiza uma versão mais leve do corte. A exportação mantém a cadência da gravação até 60 fps, tenta H.264 por NVIDIA NVENC e usa o codificador de CPU com threads limitadas se o driver ou o FFmpeg não disponibilizar a aceleração. A transcrição usa Whisper Base com quantização de 8 bits na CPU. Deixe espaço em disco para o vídeo original, as prévias e os arquivos exportados.

## Executar pelo terminal

Na pasta `studio-v2`, use o Python do ambiente virtual, se tiver instalado as legendas locais, ou o Python do sistema. Informe caminhos explícitos se os executáveis do FFmpeg estiverem em outra pasta.

```powershell
py -3.12 -m studio --help
py -3.12 -m studio --ffmpeg "C:\Ferramentas\ffmpeg\bin\ffmpeg.exe" --ffprobe "C:\Ferramentas\ffmpeg\bin\ffprobe.exe"
```

Em Linux, execute `python3 -m studio` na mesma pasta com FFmpeg e FFprobe no PATH.

## Validação

Com FFmpeg e FFprobe no PATH, abra a pasta `studio-v2` e execute `python3 -m unittest discover -s tests -v` ou `py -3.12 -m unittest discover -s tests -v` no Windows. A suíte gera arquivos de vídeo e áudio com FFmpeg e verifica a seleção contextual, o reenquadramento, o tempo das legendas nos quadros exportados, a reprodução compatível e a persistência dos projetos.

No Linux, também foi testado o fluxo no Chromium, da importação ao download do MP4. A análise e a exportação foram exercitadas com uma gravação de jogo do Midnight Grid. A transcrição foi exercitada offline com fala humana em português e um modelo Whisper Base local. A validação de desempenho no Windows com a RTX 3050 e uma rodada com gameplay de GTA V continuam pendentes. [Midnight Grid](https://github.com/mikenevermiss/midnight-grid) · [Fonte da amostra de fala](https://github.com/freds0/CML-TTS-Dataset)
