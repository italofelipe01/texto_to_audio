# Texto para Áudio

![Version](https://img.shields.io/badge/version-v3.0.0-blue?style=for-the-badge)
![License](https://img.shields.io/badge/license-MIT-green?style=for-the-badge)
![Python](https://img.shields.io/badge/python-3.11%2B-blueviolet?style=for-the-badge)
![FFmpeg](https://img.shields.io/badge/FFmpeg-6%2B-007808?style=for-the-badge)
[![CI](https://github.com/italofelipe01/texto_to_audio/actions/workflows/ci.yml/badge.svg)](https://github.com/italofelipe01/texto_to_audio/actions/workflows/ci.yml)

Converte textos e documentos em **áudio com qualidade de estúdio** usando **vozes neurais gratuitas** e uma **cadeia completa de pós-produção com FFmpeg** — tudo automatizado, com interface web, linha de comando e pasta monitorada.

> Escreva (ou solte um PDF/EPUB/DOCX) → escolha um perfil → receba MP3/M4B com capítulos, legendas sincronizadas, vídeo para YouTube/Reels e um relatório de qualidade.

Também faz o caminho inverso, **[áudio para texto](#áudio-para-texto)**: transcrição local de gravações em TXT, SRT, WebVTT e JSON.

---

## Sumário

- [Destaques](#destaques)
- [Início rápido](#início-rápido)
- [Interface web](#interface-web)
- [Áudio para texto](#áudio-para-texto)
- [Linha de comando](#linha-de-comando)
- [Automação: pasta monitorada](#automação-pasta-monitorada)
- [Perfis prontos](#perfis-prontos)
- [Motores de voz gratuitos](#motores-de-voz-gratuitos)
- [Pós-produção com FFmpeg](#pós-produção-com-ffmpeg)
- [Formatos de entrada e saída](#formatos-de-entrada-e-saída)
- [Dicionário de pronúncia](#dicionário-de-pronúncia)
- [Configuração](#configuração)
- [API REST](#api-rest)
- [Arquitetura](#arquitetura)
- [Desenvolvimento](#desenvolvimento)
- [Solução de problemas](#solução-de-problemas)
- [Uso responsável e licenças](#uso-responsável-e-licenças)

## Destaques

- **Vozes neurais gratuitas, sem chave de API**: Microsoft Edge Neural (online) e **Piper** (offline após baixar o modelo), com gTTS e eSpeak NG como reserva.
- **Fallback automático**: se a internet cair ou um serviço falhar, o próximo motor assume sozinho, sem intervenção.
- **Pós-produção profissional com FFmpeg**: reamostragem SoX, velocidade e tom com Rubber Band (preservando formantes), remoção de silêncios, EQ de presença, de-esser, compressor, **loudness EBU R128 em 2 passagens**, trilha de fundo com **ducking automático**, vinhetas, capas e **capítulos**.
- **Entregáveis prontos**: MP3, M4B (audiobook), M4A, Opus, FLAC e WAV; legendas **SRT/WebVTT**; **vídeo MP4** (16:9, 9:16 ou 1:1) com forma de onda, título e legendas embutidas; imagem da forma de onda; relatório técnico.
- **Lê documentos**: TXT, Markdown, HTML, DOCX, ODT, EPUB e PDF. Títulos viram capítulos automaticamente.
- **Interface web** responsiva, com amostra de voz, progresso em tempo real, player com forma de onda e **transcrição sincronizada** (destaca a frase falada).
- **Mínimo de intervenção manual**: Docker com tudo incluído, pasta monitorada, cache de trechos (re-execuções instantâneas), novas tentativas automáticas, limpeza automática de jobs antigos e `tta doctor` para diagnóstico.

## Início rápido

Se ainda precisar baixar o repositório, clone-o e entre na pasta.

```text
git clone https://github.com/italofelipe01/texto_to_audio.git
cd texto_to_audio
```

Para as duas opções abaixo, use a raiz do repositório, onde estão `pyproject.toml` e `docker-compose.yml`.

### Opção 1 — Docker no Windows, Linux ou macOS

Use o Docker Desktop ou o Docker Engine com o plugin Compose. No Windows, deixe o Docker Desktop rodando no modo de contêineres Linux. Estes comandos rodam no terminal do host. O Python, o FFmpeg e o eSpeak NG já vêm na imagem.

```text
docker compose version
docker compose up -d --build
docker compose ps
docker compose exec web tta doctor
```

- Abra **http://localhost:8000**. A variável `TTA_PORT` no `.env` altera a porta no host.
- O serviço `watcher` monitora `data/entrada` e grava o resultado em `data/saida`, na raiz do repositório.
- Use `docker compose logs -f web watcher` para acompanhar os serviços e `docker compose down` para encerrá-los.

A build tenta baixar a voz Piper `pt_BR-faber-medium`. Se o download falhar durante a build, rode `docker compose exec web tta download-voice pt_BR-faber-medium` com internet para salvar a voz no volume de dados antes de usá-la offline.

### Opção 2 — Instalação local

Use **Python 3.11 ou mais recente**. Instale o **FFmpeg 6 ou mais recente** e confira se `ffmpeg -version` e `ffprobe -version` funcionam no seu terminal.

- Ubuntu/Debian — `sudo apt install python3-venv ffmpeg`. Confira a versão do FFmpeg fornecida pela sua distribuição.
- macOS — `brew install ffmpeg`, se você usa Homebrew.
- Windows — `winget install --id Gyan.FFmpeg --exact`. Abra outro terminal após instalar para recarregar o `PATH`.

Crie e ative o ambiente com o bloco do seu terminal. Depois, siga para [Instalar e executar na `.venv` ativa](#instalar-e-executar-na-venv-ativa).

#### Windows com PowerShell

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
```

Se a política de execução bloquear o `Activate.ps1`, use os comandos abaixo. Nos demais exemplos do README, substitua `python` por `.\.venv\Scripts\python.exe` e `tta` por `.\.venv\Scripts\tta.exe`.

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[all]"
.\.venv\Scripts\tta.exe doctor
.\.venv\Scripts\tta.exe serve
```

#### Windows com Prompt de Comando (cmd.exe)

```bat
python -m venv .venv
.venv\Scripts\activate.bat
```

#### Linux e macOS com Bash ou Zsh

```bash
python3 -m venv .venv
source .venv/bin/activate
```

#### Instalar e executar na `.venv` ativa

```text
python -m pip install -e ".[all]"
tta doctor
tta serve
```

`.[all]` instala a interface web, o suporte a PDF e o Piper. Para instalar só a interface web e o suporte a PDF, use `python -m pip install -r requirements.txt`. Depois de executar `serve`, abra **http://127.0.0.1:8000**.

Para usar o Piper offline, baixe o modelo com `tta download-voice pt_BR-faber-medium` enquanto ainda há internet. Escolha **Piper** na interface ou execute `tta synth exemplos/exemplo.md --engine piper --no-fallback` para limitar a conversão ao Piper pela linha de comando.

## Interface web

`tta serve` (ou Docker) abre uma interface em português com:

1. **Conteúdo** — digite/cole o texto (com contador e duração estimada) ou arraste um arquivo.
2. **Perfil de saída** — Padrão, Audiobook, Podcast, Acessibilidade, Vídeo (YouTube), Vídeo vertical e Rascunho.
3. **Voz** — idioma, motor, voz, velocidade e tom, com botão **Ouvir amostra**.
4. **Pós-produção FFmpeg** — formatos, alvo de loudness, true peak, tratamento de voz e pausas.
5. **Trilha e vinhetas** — música de fundo com ducking, abertura e encerramento.
6. **Vídeo, legendas e capa** — MP4 16:9/9:16/1:1, visualização, legendas embutidas, capa.
7. **Metadados e pronúncia** — autor, álbum e dicionário de pronúncia.

O resultado aparece com player (forma de onda clicável, velocidade 0,75×–2×), capítulos, transcrição que acompanha a leitura, downloads individuais ou em `.zip` e um painel de qualidade (loudness medida, pico, LRA, motor usado, cache). O histórico fica salvo no servidor e as preferências no navegador. Atalho: <kbd>Ctrl</kbd> + <kbd>Enter</kbd> gera o áudio.

> ⚠️ A interface não tem login. Para expor na internet, coloque-a atrás de um proxy com autenticação (ex.: Caddy/Nginx com basic auth).

## Áudio para texto

Reconhecimento de fala **local, em CPU** (faster-whisper, modelo `small` multilíngue), com foco em português do Brasil. Depois de baixar o modelo, funciona sem internet. É opcional e vem desativado.

```text
python -m pip install -e ".[all,stt]"
tta download-model small
tta transcribe reuniao.m4a --lang pt --formats txt,srt,vtt,json -o saida/reuniao
```

Para usar na web, defina `TTA_STT_ENABLED=true` antes de `tta serve` e escolha **Áudio para texto**: envio com progresso, player, segmentos clicáveis, cópia do texto, downloads e histórico. Há também pasta monitorada (`tta watch --mode stt`) e a rota `POST /api/transcriptions`.

Instalação por ambiente, Docker, configuração, API, privacidade e limitações: [`docs/TRANSCRICAO.md`](docs/TRANSCRICAO.md).

## Linha de comando

Com a `.venv` ativa, execute `tta` no terminal. No Docker, use `docker compose exec web tta` para comandos como `doctor` e `presets`. Para converter arquivos com esse comando no Docker, coloque-os no diretório `data` do host e informe os caminhos correspondentes em `/data` no contêiner.

```text
# Texto direto
tta synth -t "Olá! Este é um teste." --play

# Um ou vários arquivos (cada um vai para uma subpasta de saída)
tta synth livro.epub capitulo.docx relatorio.pdf --preset audiobook -o saida/

# Escolhendo voz, velocidade e tom
tta synth roteiro.md --voice pt-BR-AntonioNeural --rate 10 --pitch -1

# Podcast com trilha, vinhetas e capa
tta synth episodio.md --preset podcast --music trilha.mp3 --intro vinheta.mp3 --cover capa.jpg

# Vídeo vertical para Reels/Shorts com legendas embutidas
tta synth post.txt --preset shorts --background fundo.jpg
```

Para ler da entrada padrão no Bash, use `cat artigo.txt | tta synth - --formats mp3,opus`. Para abrir o mesmo arquivo diretamente em qualquer terminal, use `tta synth artigo.txt --formats "mp3,opus"`. A opção `--play` requer `ffplay` no `PATH`.

Outros comandos:

| Comando | O que faz |
|---|---|
| `tta voices [--engine edge] [--lang pt-BR]` | Lista as vozes disponíveis |
| `tta presets` | Lista os perfis prontos |
| `tta doctor [--online] [--json]` | Diagnóstico: FFmpeg, filtros, encoders, motores, dependências e conectividade |
| `tta watch [pasta]` | Monitora uma pasta e converte o que chegar |
| `tta serve [--host 0.0.0.0] [--port 8000]` | Interface web |
| `tta download-voice pt_BR-faber-medium` | Baixa uma voz Piper para uso offline |
| `tta transcribe gravacao.m4a [-o pasta]` | Transcreve uma gravação |
| `tta download-model small` | Baixa o modelo de transcrição |
| `tta cache info\|prune\|clear` | Gerencia o cache de trechos |

Todas as opções: `tta synth --help`. O comando antigo continua funcionando:
`python src/tts_converter.py "texto" -o audio.mp3 --no-play`.

## Automação: pasta monitorada

```text
tta watch data/entrada -o data/saida --preset audiobook
```

```
data/entrada/              ← solte .txt .md .html .docx .odt .epub .pdf aqui
data/entrada/livro.json    ← (opcional) opções só para "livro.*"
data/entrada/processados/  ← originais movidos após sucesso
data/entrada/falhas/       ← originais + livro.pdf.erro.txt explicando o problema
data/saida/livro/          ← áudio, legendas, vídeo e relatório
```

O arquivo de opções (`<mesmo-nome>.json`) aceita os campos de `options` da API e também caminhos para arquivos auxiliares como capa e trilha. Os caminhos relativos partem da pasta de entrada. Veja [`exemplos/audiobook.json`](exemplos/audiobook.json) e ajuste `cover` para apontar para uma imagem existente ou remova esse campo. No Docker, o serviço `watcher` já monitora a pasta continuamente.

## Perfis prontos

| Perfil | Saídas principais | Loudness | Detalhes |
|---|---|---|---|
| `padrao` | MP3 + SRT/VTT | -16 LUFS / -1,5 dBTP | Voz tratada, capítulos |
| `audiobook` | M4B + MP3 | -18 LUFS / -3 dBTP | 44,1 kHz, ritmo -5%, pausas longas e capítulos |
| `podcast` | MP3 | -16 LUFS / -1 dBTP | EQ + de-esser + compressor, trilha a -18 dB com ducking |
| `acessibilidade` | MP3 + Opus | -16 LUFS | Fala 10% mais lenta, pausas maiores, transcrição sincronizada |
| `video` | MP3 + MP4 1920×1080 | -14 LUFS / -1 dBTP | Forma de onda, título e legendas embutidas |
| `shorts` | MP3 + MP4 1080×1920 | -14 LUFS / -1 dBTP | Legendas grandes para Reels/Shorts/TikTok |
| `rascunho` | MP3 | sem normalização | O mais rápido, para revisar o texto |

Qualquer opção pode ser sobrescrita (ex.: `--preset audiobook --rate 0`).

## Motores de voz gratuitos

| Motor | Qualidade | Internet | Velocidade | Observações |
|---|---|---|---|---|
| **Edge Neural** (`edge`) | ★★★★★ neural | Sim | nativa | Vozes pt-BR Francisca, Antonio e Thalita (multilíngue). Informa limites de frases → legendas mais precisas. |
| **Piper** (`piper`) | ★★★★ neural | Só para baixar o modelo | nativa | Vozes pt-BR: faber, cadu, jeff e edresson. Por padrão, baixa o modelo se ele ainda não estiver presente. |
| **gTTS** (`gtts`) | ★★★ | Sim | via FFmpeg | Voz do Google Tradutor; sotaques pt-BR e pt-PT. |
| **eSpeak NG** (`espeak`) | ★★ robótica | Não | nativa | Disponível quando `espeak-ng` ou `espeak` está no `PATH`. Já vem no Docker. |

No modo `auto` a ordem é **Edge → Piper → gTTS → eSpeak**. Cada trecho tem até 3 tentativas com espera crescente; se um motor falhar de vez, o job inteiro é refeito com o próximo (para não misturar vozes) e o relatório registra o motivo.

## Pós-produção com FFmpeg

| Etapa | Filtros / recursos | Para quê |
|---|---|---|
| Normalização dos trechos | `aresample` (SoX, precisão 28 bits), `aformat` | Formato único 48 kHz mono, alta fidelidade |
| Velocidade e tom | `rubberband` (formantes preservados) ou `atempo`/`asetrate` | Mudar ritmo/tom sem “voz de esquilo” |
| Ritmo | `silenceremove` + `areverse` + `apad` | Remove silêncios das pontas e aplica pausas consistentes (frase, parágrafo, capítulo) |
| União | concat demuxer (`-c copy`) | Junta centenas de trechos sem perdas |
| Tratamento de voz | `highpass`, `equalizer`, `deesser`, `acompressor` | Corta ruído grave, dá presença, reduz “s” sibilantes, uniformiza a dinâmica |
| Trilha e vinhetas | `-stream_loop`, `adelay`, `sidechaincompress`, `amix`, `afade`, `concat` | Música em loop que abaixa sozinha quando a voz fala, com fade e vinhetas |
| Loudness | `loudnorm` em **2 passagens** (modo linear) | Volume padronizado (EBU R128) sem distorção |
| Codificação | `libmp3lame`, `aac`, `libopus`, `flac`, `pcm_s16le` | Formatos para cada plataforma |
| Metadados | FFMETADATA, ID3v2, `attached_pic` | Título, autor, álbum, **capítulos** e **capa** embutidos |
| Visual | `showwavespic`, `showwaves`, `showfreqs`, `drawtext`, `subtitles` (libass) | Imagem da onda, vídeo com onda/barras, título e legendas |
| Controle de qualidade | `loudnorm` (medição), `ffprobe` | Relatório com LUFS integrados, true peak e LRA |

Detalhes e comandos equivalentes: [`docs/PIPELINE.md`](docs/PIPELINE.md).

## Formatos de entrada e saída

**Entrada:** `.txt`, `.md`, `.markdown`, `.html`, `.htm`, `.xhtml`, `.docx`, `.odt`, `.epub`, `.pdf` (PDF precisa ter texto; digitalizados exigem OCR antes, ex.: `ocrmypdf`). Codificações UTF-8, Windows-1252 e Latin-1 são detectadas automaticamente. Títulos (`#` no Markdown, estilos “Título” no Word, `<h1>`… no HTML/EPUB, linhas como “Capítulo 3”) viram capítulos.

**Saída** (na pasta do job, com nome baseado no título):

| Arquivo | Conteúdo |
|---|---|
| `nome.mp3`, `.m4b`, `.m4a`, `.opus`, `.flac`, `.wav` | Áudio com metadados (e capítulos/capa quando o formato suporta) |
| `nome.srt`, `nome.vtt` | Legendas sincronizadas (até 2 linhas de 42 caracteres) |
| `nome.mp4` | Vídeo H.264/AAC com fundo, forma de onda, título e legendas |
| `nome.transcricao.json` | Frases com início/fim e capítulos (usado pelo player web) |
| `nome.onda.png`, `nome.picos.json` | Forma de onda em imagem e em dados |
| `nome.capa.jpg` | Capa quadrada 1400×1400 |
| `nome.relatorio.json` | Motor, voz, durações, loudness medida, tempos de cada etapa e opções usadas |

## Dicionário de pronúncia

Corrija siglas, nomes e termos técnicos sem alterar as legendas:

```text
IA = i a
TTS = tê tê ésse
FFmpeg = éfe éfe ém pég
```

Use `--lexicon arquivo.txt`, o campo da interface web, ou salve em `data/pronuncia.txt` para valer em todos os jobs. Termos em MAIÚSCULAS diferenciam maiúsculas de minúsculas. Exemplo: [`exemplos/pronuncia.txt`](exemplos/pronuncia.txt).

## Configuração

As variáveis de ambiente são opcionais. No Docker, copie `.env.example` para `.env` na raiz do projeto. Na instalação local, defina as variáveis no terminal que vai executar `tta`, por exemplo, `export TTA_ENGINE=piper` no Bash/Zsh, `$env:TTA_ENGINE = 'piper'` no PowerShell ou `set TTA_ENGINE=piper` no Prompt de Comando.

| Variável | Padrão | Descrição |
|---|---|---|
| `TTA_DATA_DIR` | `data` | Pasta base (saídas, cache, jobs, vozes) |
| `TTA_OUTPUT_DIR` | `data/saida` | Saída do CLI e do `tta watch` local. O serviço `watcher` do Compose usa `/data/saida`. |
| `TTA_ENGINE` | `auto` | Motor padrão de `tta synth`. Para escolher o motor por arquivo no watcher, use a chave `engine` no JSON de opções. |
| `TTA_LANG` | `pt-BR` | Idioma padrão de `tta synth` e `tta watch`. |
| `TTA_MAX_JOBS` | `2` | Jobs simultâneos na interface web |
| `TTA_MAX_WORKERS` | `4` | Trechos sintetizados em paralelo |
| `TTA_MAX_CHARS` | `500000` | Limite de caracteres por texto |
| `TTA_MAX_UPLOAD_MB` | `50` | Limite por arquivo enviado |
| `TTA_JOB_TTL_DAYS` | `7` | Apaga jobs concluídos após N dias (0 = nunca) |
| `TTA_CACHE_MAX_MB` | `2048` | Tamanho máximo do cache de trechos |
| `TTA_PIPER_VOICES_DIR` | `data/piper-voices` | Pastas de modelos Piper. Separe por `:` no Linux, macOS e em contêineres, ou por `;` no Windows local. A imagem Docker usa `/data/piper-voices:/opt/piper-voices`. |
| `TTA_PIPER_AUTO_DOWNLOAD` | `true` | Baixa a voz Piper no primeiro uso |
| `TTA_LEXICON` | `data/pronuncia.txt` | Dicionário de pronúncia global |
| `TTA_PROXY` | — | Proxy HTTP para o Edge TTS |
| `TTA_CA_BUNDLE` | — | Certificado extra para redes com inspeção TLS |
| `TTA_FFMPEG`, `TTA_FFPROBE` | `ffmpeg`, `ffprobe` | Caminhos alternativos dos binários |
| `TTA_KEEP_WORK` | — | Mantém a pasta temporária `.trabalho` (depuração) |
| `TTA_STT_ENABLED` | `false` | Ativa a transcrição. Demais variáveis `TTA_STT_*` em [`docs/TRANSCRICAO.md`](docs/TRANSCRICAO.md#configuração) |

## API REST

Documentação interativa em `http://localhost:8000/docs`.

| Método | Rota | Descrição |
|---|---|---|
| `GET` | `/api/health` | Saúde do serviço |
| `GET` | `/api/capabilities` | Motores, recursos do FFmpeg, formatos, perfis e limites |
| `GET` | `/api/voices?engine=auto&lang=pt` | Vozes disponíveis |
| `POST` | `/api/preview` | Amostra curta em MP3 (`{"voice": "...", "rate": 0, "pitch": 0}`) |
| `POST` | `/api/jobs` | Cria um job com `options` em JSON e `text` ou `file` em um formulário multipart. Os campos opcionais são os arquivos `music`, `intro`, `outro`, `cover` e `background`, além do texto `lexicon`. |
| `GET` | `/api/jobs` · `/api/jobs/{id}` | Lista / detalha jobs |
| `GET` | `/api/jobs/{id}/events` | Progresso em tempo real (Server-Sent Events) |
| `POST` | `/api/jobs/{id}/cancel` | Cancela |
| `DELETE` | `/api/jobs/{id}` | Exclui o job e seus arquivos |
| `GET` | `/api/jobs/{id}/files/{nome}` · `/api/jobs/{id}/zip` | Baixa um arquivo (com suporte a Range) ou tudo em ZIP |

Exemplo no Bash, a partir da raiz do repositório. No PowerShell ou no Prompt de Comando, use `curl.exe` no lugar de `curl`.

```bash
curl -F "options=<exemplos/audiobook.json" -F "file=@exemplos/exemplo.md" http://localhost:8000/api/jobs
```

## Arquitetura

```mermaid
flowchart LR
    A[Texto / TXT MD HTML DOCX ODT EPUB PDF] --> B[Extração e limpeza<br/>capítulos, pronúncia]
    B --> C[Divisão em trechos<br/>por frases]
    C --> D{Motores de voz<br/>Edge → Piper → gTTS → eSpeak}
    D -->|cache + 3 tentativas<br/>em paralelo| E[Trechos de áudio]
    E --> F[FFmpeg: reamostragem, tom/velocidade,<br/>silêncios e pausas]
    F --> G[Concat → voz tratada → trilha com ducking<br/>→ vinhetas → loudnorm 2 passagens]
    G --> H[MP3 / M4B / Opus / FLAC<br/>capítulos, capa, tags]
    G --> I[SRT / VTT / transcrição]
    G --> J[Vídeo MP4 + forma de onda]
    H & I & J --> K[Relatório de qualidade]
```

```
src/texto_to_audio/
├── cli.py            # comando "tta"
├── pipeline.py       # orquestração: texto → voz → FFmpeg → entregáveis
├── text.py           # leitura de arquivos, limpeza, frases, trechos, pronúncia
├── engines/          # edge, piper, gtts, espeak + fallback automático
├── ffmpeg.py         # todas as etapas de pós-produção
├── subtitles.py      # SRT, WebVTT e transcrição
├── transcription.py  # áudio para texto: mídia → reconhecimento → arquivos
├── asr.py            # adaptador do faster-whisper e processo filho
├── stt_models.py     # catálogo e download verificado dos modelos
├── presets.py        # opções de job e perfis prontos
├── cache.py          # cache de trechos sintetizados
├── watch.py          # pasta monitorada
└── web/              # API FastAPI + interface (HTML/CSS/JS sem build)
```

## Desenvolvimento

Com a `.venv` ativa, os comandos abaixo funcionam em Windows, Linux e macOS.

```text
python -m pip install -e ".[all,dev]"
python -m pytest -q
python -m ruff check src tests
python -m ruff format --check src tests
```

Os testes de síntese usam um motor de voz simulado e pulam os casos que precisam de `ffmpeg` e `ffprobe` quando os binários estão ausentes. Com `make` instalado, também estão disponíveis `make test`, `make lint` e `make format`.

O CI (GitHub Actions) roda lint e testes no Ubuntu com Python 3.11, 3.12 e 3.13 e valida a imagem Docker em pushes para `main` e em pull requests.

## Solução de problemas

| Sintoma | Solução |
|---|---|
| `source` não reconhecido no PowerShell | Use `Activate.ps1` ou os comandos diretos da [seção do PowerShell](#windows-com-powershell). |
| `FFmpeg/ffprobe não encontrados` | Confira `ffmpeg -version` e `ffprobe -version` no mesmo terminal de `tta doctor`. No Docker, use `docker compose exec web tta doctor`. |
| A interface mostra `FFmpeg ausente` depois de instalar pelo WinGet | Encerre `tta serve` com `Ctrl+C`. No PowerShell que vai executar o servidor, rode `$env:Path += ';' + [Environment]::GetEnvironmentVariable('Path', 'User')` para carregar o `PATH` atualizado do usuário. Rode `tta doctor` e inicie `tta serve` novamente. |
| “Todos os motores de voz falharam” | Veja o motivo de cada motor na mensagem. Para preparar a instalação local para uso offline, instale o Piper e rode `tta download-voice pt_BR-faber-medium` enquanto há internet. |
| Erro de certificado no Edge em rede corporativa | Defina `TTA_CA_BUNDLE` com o certificado da empresa (e `TTA_PROXY` se houver proxy). |
| PDF sem texto | O PDF é digitalizado: aplique OCR (`ocrmypdf entrada.pdf saida.pdf`). |
| Pronúncia errada de siglas | Use o [dicionário de pronúncia](#dicionário-de-pronúncia). |
| Vídeo demorado | Para gerar apenas áudio e seus arquivos auxiliares, escolha um perfil como `padrao` e omita `--video`. Se quiser manter o MP4, use `--video-style none` para remover a visualização da forma de onda. |
| Permissão negada em `./data` (Docker no Linux) | O contêiner ajusta as permissões no início; se persistir: `sudo chown -R 1000:1000 data`. |

## Uso responsável e licenças

- Código sob licença **MIT** — veja [LICENSE](LICENSE).
- O motor **Edge** usa o serviço de leitura em voz alta do Microsoft Edge por meio da biblioteca não oficial `edge-tts`; o **gTTS** usa o Google Tradutor de forma não oficial. Ambos podem mudar sem aviso e são indicados para uso pessoal, educacional e de acessibilidade. Para uso comercial em escala, prefira serviços oficiais (ex.: Azure AI Speech, que tem camada gratuita) ou o **Piper**, que roda localmente.
- Cada voz Piper tem a própria licença (veja o cartão do modelo em huggingface.co/rhasspy/piper-voices).
- Use trilhas e imagens livres de direitos ou de sua autoria.
- Transcreva apenas gravações que você tem autorização para processar, e revise o texto: o reconhecimento automático erra.

Análise técnica completa da versão anterior e o que mudou: [`docs/ANALISE.md`](docs/ANALISE.md) · Histórico: [`CHANGELOG.md`](CHANGELOG.md).

## 👤 Autor

**Ítalo Felipe Lira de Morais**
