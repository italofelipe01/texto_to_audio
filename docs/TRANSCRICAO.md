# Áudio para texto

Transcrição local, em CPU, com [faster-whisper](https://github.com/SYSTRAN/faster-whisper). Depois de baixar o modelo, funciona sem internet, e as gravações não saem da sua máquina. O recurso vem **desativado**.

## Instalação

Em todos os casos você precisa de FFmpeg e ffprobe no `PATH` (já vêm na imagem Docker).

### Windows (PowerShell)

```powershell
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[all,stt]"
$env:TTA_STT_ENABLED = 'true'
tta download-model small
tta doctor
tta serve
```

No Prompt de Comando, ative com `.venv\Scripts\activate.bat` e use `set TTA_STT_ENABLED=true`. Pare o `tta serve` antes de instalar: no Windows, o `pip` não consegue substituir o `tta.exe` em uso.

### Linux e macOS

```bash
source .venv/bin/activate
python -m pip install -e ".[all,stt]"
export TTA_STT_ENABLED=true
tta download-model small
tta doctor
tta serve
```

O macOS ainda não foi validado.

### Docker Compose

No `.env`:

```text
WITH_STT=true
TTA_STT_ENABLED=true
```

```text
docker compose build web
docker compose run --rm web tta download-model small
docker compose up -d
docker compose exec web tta doctor
```

O modelo fica em `/data/stt-models`, no mesmo volume dos demais dados, e pode ser baixado antes de desconectar a máquina.

## O modelo

| Item | Valor |
|---|---|
| Identificador | `small` (Whisper small multilíngue, CTranslate2, `int8`) |
| Origem | [Systran/faster-whisper-small](https://huggingface.co/Systran/faster-whisper-small) |
| Revisão fixada | `536b0662742c02347bc0e980a01041f333bce120` |
| Licença | MIT (modelo e faster-whisper) |
| Tamanho | cerca de 486 MB |
| Motor testado | faster-whisper 1.2.1, CTranslate2 4.9.1 |

`tta download-model` baixa para uma pasta temporária, confere o SHA-256 de cada arquivo e só então promove a pasta. Dois downloads simultâneos se coordenam por um bloqueio. A transcrição nunca baixa nada. Respeita `TTA_PROXY` e `TTA_CA_BUNDLE`.

`tta doctor` distingue FFmpeg ausente, pacote ausente, modelo ausente ou incompleto e recurso desativado. A checagem do modelo compara os tamanhos; para refazer a verificação completa, apague a pasta do modelo e baixe de novo.

## Uso

### Interface web

Escolha **Áudio para texto**, envie a gravação, selecione português ou detecção automática e os formatos. No resultado há player, texto, botão **Copiar**, segmentos clicáveis e downloads. O histórico mistura narrações e transcrições.

### Linha de comando

```text
tta transcribe reuniao.m4a --lang pt --formats txt,srt,vtt,json -o saida/reuniao
```

- A pasta de saída precisa ser nova ou estar vazia. Sem `-o`, usa `data/saida/<nome>`.
- Códigos de saída: `0` sucesso (inclusive sem fala), `2` argumentos inválidos, `1` falha, `130` interrompido.
- O comando funciona mesmo com `TTA_STT_ENABLED=false`: a variável controla a web e a pasta monitorada.

### Pasta monitorada

```text
tta watch --mode stt data/entrada-stt -o data/saida-stt
```

No Docker: `docker compose --profile stt up -d`.

```text
data/entrada-stt/reuniao.m4a      ← gravação
data/entrada-stt/reuniao.json     ← opcional: {"language": "auto", "formats": ["txt"]}
data/entrada-stt/em-andamento/    ← arquivo reivindicado durante o processamento
data/entrada-stt/processados/     ← originais após sucesso
data/entrada-stt/falhas/          ← originais + reuniao.m4a.erro.txt
data/saida-stt/reuniao/           ← transcrição (reenvios viram reuniao-2, reuniao-3…)
```

Envie o `.json` **antes** da gravação. Só uma instância por pasta (a segunda é recusada). Depois de uma queda, os arquivos em `em-andamento/` voltam para a entrada na próxima partida.

A retenção por `TTA_JOB_TTL_DAYS` **não** vale para `processados/`, `falhas/`, `saida-stt/` nem para saídas da CLI. Defina sua própria política de limpeza.

## Entradas e saídas

**Entrada:** WAV, MP3, M4A, FLAC, OGG, Opus, WebM e MP4 com áudio. É usada a faixa de áudio marcada como padrão ou, sem marcação, a primeira. Havendo outras, o resultado avisa.

**Saída:** `txt` (parágrafo novo a cada pausa de 2 s), `srt`, `vtt` e `json`:

```json
{
  "schema_version": 1,
  "language": "pt",
  "duration": 4.2,
  "speech_detected": true,
  "segments": [{"start": 0.8, "end": 3.6, "text": "Bom dia. Vamos começar a reunião."}]
}
```

Os tempos são em segundos a partir do início da faixa decodificada. Sem fala, o texto é vazio e `speech_detected` é `false`; com detecção automática, `language` fica `null`.

O motor usa detecção de atividade de voz e tempos por palavra, e divide um segmento quando há 2 s ou mais entre duas palavras. Sem isso, o fim de uma frase podia ser deslocado para depois de um silêncio longo.

## Configuração

| Variável | Padrão | Uso |
|---|---|---|
| `TTA_STT_ENABLED` | `false` | Ativa a transcrição na web e na pasta monitorada |
| `TTA_STT_MODEL` | `small` | Modelo do catálogo |
| `TTA_STT_MODELS_DIR` | `<TTA_DATA_DIR>/stt-models` | Onde ficam os pesos |
| `TTA_STT_LANGUAGE` | `pt` | Idioma padrão ou `auto` |
| `TTA_STT_MAX_SECONDS` | `3600` | Duração máxima por arquivo |
| `TTA_STT_MAX_JOBS` | `1` | Transcrições simultâneas na web |
| `TTA_STT_QUEUE_SIZE` | `4` | Transcrições aguardando na web |
| `TTA_STT_TIMEOUT_SECONDS` | `7200` | Tempo máximo após sair da fila |

Valores não positivos são ignorados, um idioma inválido vira `pt`, e ambos aparecem no `tta doctor`.

`TTA_MAX_JOBS` continua sendo o teto de todos os jobs da web. `TTA_MAX_UPLOAD_MB` (padrão `50`) limita o envio pela web: uma hora de WAV passa desse limite, e uma hora de MP3 a 128 kbps também. Aumente-o se precisar.

**Disco e memória.** Uma hora de áudio gera cerca de 115 MB de PCM temporário, além da entrada (a web a recebe primeiro na pasta temporária do sistema e depois a copia), da cópia de escuta (cerca de 29 MB) e das saídas. Cada transcrição carrega o modelo em um processo próprio; em um teste com um minuto de áudio o pico ficou perto de 700 MB. Meça no seu hardware antes de aumentar a concorrência.

Opere a web com **um único processo** por pasta de dados: a fila e o cancelamento ficam em memória.

## API

| Método | Rota | Descrição |
|---|---|---|
| `GET` | `/api/capabilities` | Campo `stt`: ativação, disponibilidade, motivo, comando para corrigir, idiomas, extensões, limites e modelo |
| `POST` | `/api/transcriptions` | Multipart com `file` e `options` opcional, ex.: `{"language":"pt","formats":["txt","srt"]}`. Responde `202` |
| `GET` | `/api/jobs?kind=stt` | Histórico filtrado |
| `GET` | `/api/jobs/{id}/transcript` | JSON canônico (`409` enquanto processa) |
| `GET` | `/api/jobs/{id}/audio` | Cópia de escuta em M4A, com Range |

Detalhe, eventos, cancelamento, exclusão, arquivos e ZIP usam as rotas dos demais jobs.

```bash
curl -F 'options={"language":"pt"}' -F "file=@reuniao.m4a" http://127.0.0.1:8000/api/transcriptions
```

**Recusas no envio:** `413` arquivo grande demais, `415` extensão não aceita, `422` opções ou formulário inválido, `429` fila cheia, `503` transcrição indisponível.

**Falhas depois do `202`** encerram o job em `error`, com `error_code`: `no_audio`, `unreadable_media`, `decode_failed`, `too_long`, `disk_full`, `timeout`, `out_of_memory`, `recognition_failed`, `invalid_timestamps`, `io_error`, `interrupted`, `internal_error`, além dos de instalação (`ffmpeg_missing`, `package_missing`, `model_missing`, `model_incomplete`).

## Privacidade

- A interface **não tem login** e o histórico é compartilhado: qualquer pessoa com acesso lê todas as transcrições. Mantenha o uso local ou coloque um proxy com autenticação. Para uso por várias pessoas com dados separados, falta autorização por job.
- A gravação enviada pela web é apagada ao fim do processamento; ficam a cópia de escuta e os textos, até a exclusão ou o prazo de `TTA_JOB_TTL_DAYS`.
- Os logs da web registram ID do job, códigos de erro, tempos e espaço, nunca o texto. Os logs da pasta monitorada incluem o nome do arquivo.
- Com o disco cheio, exclua jobs antigos e reenvie a partir do arquivo original.

## Desativar e voltar atrás

1. Pare o watcher de áudio.
2. Cancele ou espere terminar as transcrições em andamento.
3. Reinicie com `TTA_STT_ENABLED=false`. Os resultados prontos continuam consultáveis e excluíveis.

Antes de voltar para uma **versão anterior** do programa, pare o servidor, copie `data/jobs` e retire os registros de transcrição, que a versão antiga mostraria como narrações:

```text
python -c "import json,pathlib,shutil; o=pathlib.Path('data/jobs'); d=pathlib.Path('data/jobs-stt'); d.mkdir(exist_ok=True); [shutil.move(str(p.parent), str(d/p.parent.name)) for p in list(o.glob('*/job.json')) if json.loads(p.read_text(encoding='utf-8')).get('kind')=='stt']"
```

## Antes de liberar para uso: avaliação de qualidade

Os padrões atuais ainda não foram validados com gravações reais. Monte um conjunto autorizado em pt-BR (fala limpa, ruído, sotaques, silêncio e pausas longas), com transcrição humana, e rode:

```text
python scripts/avaliar_stt.py amostras/ --json resultado.json
```

Cada `nome.<ext>` precisa de um `nome.txt`; um `nome.srt` anotado à mão mede o desvio dos tempos. O relatório traz WER, razão processamento/duração, memória máxima, revisão do modelo e hardware. Registre as metas aprovadas junto do resultado.

## Testes

Os testes comuns usam um reconhecedor simulado e não precisam do extra `stt`. O teste com os pesos reais, sem rede, é opcional:

```text
tta download-model small
tta download-voice pt_BR-faber-medium
TTA_TEST_REAL_MODEL=1 python -m pytest tests/test_stt_model.py
```

No PowerShell: `$env:TTA_TEST_REAL_MODEL = '1'`.
