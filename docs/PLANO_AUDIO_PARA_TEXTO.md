# Plano de implementação de áudio para texto

**Estado:** implementado sobre a revisão `8a30192`, com pendências de homologação listadas na [seção 8](#8-estado-da-implementação). O texto das seções 1 a 7 é a proposta original; o comportamento entregue está em [TRANSCRICAO.md](TRANSCRICAO.md).

## 1. O que o usuário poderá fazer

Na mesma interface em que hoje gera narrações, o usuário escolherá **Áudio para texto**, enviará uma gravação, selecionará português ou detecção automática e acompanhará a transcrição. Ao terminar, poderá ler e copiar o texto, ouvir a gravação a partir de um trecho e baixar TXT, SRT, WebVTT ou JSON. Ao voltar pelo histórico, encontrará os mesmos resultados durante o período de retenção.

A primeira entrega cobre arquivos enviados pela web, CLI e pasta monitorada. A proposta usa reconhecimento local em CPU, com prioridade para português do Brasil e operação sem internet depois do provisionamento. Gravação pelo microfone, ditado ao vivo, tradução, identificação de falantes e edição persistente do texto ficam para etapas posteriores. Cada um desses recursos exige decisões próprias sobre captura, latência ou versionamento das saídas.

**Critério funcional principal.** Em uma instalação preparada e desconectada da internet, enviar uma gravação em português, receber texto correspondente à fala, clicar em um segmento e ouvi-lo no instante indicado. Na mesma instalação, gerar uma narração e abrir um job de síntese criado antes da atualização.

## 2. Pontos de integração no projeto atual

| Onde | Comportamento observado | Mudança proposta |
|---|---|---|
| [CLI](../src/texto_to_audio/cli.py) e [configuração](../src/texto_to_audio/config.py) | `tta` usa subcomandos e lê variáveis `TTA_*`. `doctor` já inspeciona os binários configurados. | Acrescentar comandos de transcrição e diagnóstico do modelo. |
| [Pipeline de síntese](../src/texto_to_audio/pipeline.py) e [FFmpeg](../src/texto_to_audio/ffmpeg.py) | A síntese parte de texto e aplica voz, pausas, mixagem e loudness. O projeto já encapsula execução e inspeção de mídia. | Criar um pipeline de reconhecimento com entrada de mídia. Reaproveitar resolução de binários e inspeção de faixas. Preservar a linha do tempo da gravação. |
| [Legendas](../src/texto_to_audio/subtitles.py) | `Cue`, `to_srt` e `to_vtt` já representam e exportam intervalos. A síntese também estima tempos a partir de frases. | Construir os cues do áudio a partir dos tempos devolvidos pelo reconhecedor. |
| [API](../src/texto_to_audio/web/app.py) e [jobs](../src/texto_to_audio/web/jobs.py) | FastAPI recebe multipart. O gerenciador usa threads, grava `job.json` e chama diretamente `Pipeline.run`. Há SSE, polling, cancelamento, downloads, ZIP e expiração. | Compartilhar o ciclo de vida do job e escolher o executor pelo tipo da operação. |
| [Interface](../src/texto_to_audio/web/static/app.js) | `showResult` espera áudio gerado. `renderTranscript` lê `sentences` e `chapters`. O histórico abre o job por ID. | Selecionar formulário e resultado por operação. Adaptar segmentos reconhecidos ao player e oferecer leitura mesmo sem reprodução. |
| [Watcher](../src/texto_to_audio/watch.py) e [Compose](../docker-compose.yml) | O watcher processa documentos e move originais para `processados` ou `falhas`. Web e watcher compartilham o volume de dados. | Adicionar modo explícito de transcrição com pastas de entrada e saída próprias. |

## 3. Motor, modelo e preparação da mídia

Adotar inicialmente **faster-whisper**, com CTranslate2 em CPU, precisão `int8` e o modelo multilíngue `small`. O motor entrega segmentos com início, fim e texto. O modelo publicado pela Systran é uma conversão do Whisper small. Validar desempenho e qualidade em gravações reais antes de fixar esses padrões para distribuição. Registrar a versão testada do motor, a revisão imutável dos pesos, a origem e as licenças nos metadados de distribuição. [Motor faster-whisper](https://github.com/SYSTRAN/faster-whisper) · [Ficha do modelo](https://huggingface.co/Systran/faster-whisper-small)

Criar o extra opcional `stt` no [pyproject.toml](../pyproject.toml). Carregar a biblioteca sob demanda. Na primeira versão, manter a composição atual de `.[all]` para preservar instalações existentes e documentar `.[all,stt]` para habilitar os dois fluxos. Validar a disponibilidade de wheels em Python 3.11–3.13 nas plataformas anunciadas antes de publicar o extra.

| Etapa | Responsabilidade e comportamento esperado |
|---|---|
| Receber | Aceitar inicialmente WAV, MP3, M4A, FLAC, OGG, Opus, WebM e MP4 com áudio. Gravar em blocos com nome interno gerado pelo servidor. Limitar bytes efetivamente recebidos. |
| Inspecionar | Executar o `ffprobe` configurado. Selecionar a primeira faixa de áudio marcada como padrão ou, na ausência dela, a primeira faixa de áudio. Registrar índice e duração. Informar quando houver outras faixas. Rejeitar mídia ilegível ou vídeo sem áudio. |
| Preparar | Decodificar a faixa selecionada em PCM mono, 16 kHz, 16 bits, com início em zero. Usar o FFmpeg do projeto, com entrada local, argumentos em lista, execução cancelável e tempo limite. Preservar silêncios e ritmo. Limitar também a quantidade de PCM produzida quando a duração declarada for desconhecida ou incorreta. |
| Reconhecer | Executar a tarefa de transcrição no idioma original. Mapear `pt-BR` da interface para `pt` do motor. Em `auto`, registrar o idioma detectado. Consumir o iterador de segmentos dentro do processamento do job. Usar detecção de atividade de voz e validar que os tempos retornam à posição original, inclusive após silêncios longos. |
| Exportar | Validar tempos finitos, ordenados, com início anterior ao fim e dentro da duração decodificada. Gerar todos os formatos a partir de uma única lista de segmentos. Publicar os arquivos somente após fechar e validar as saídas. |
| Limpar | Remover o PCM e o diretório temporário em sucesso, erro e cancelamento. Em silêncio completo, terminar com `speech_detected=false`, texto vazio e mensagem “Nenhuma fala detectada”. |

### Contratos internos propostos

Em `src/texto_to_audio/transcription.py`, definir `TranscriptionOptions` (idioma e formatos), `TranscriptSegment` (início, fim e texto) e `TranscriptionPipeline.run(source, options, output_dir, progress, cancel)`. Retornar diretório, mapa de arquivos e relatório no formato consumido pelo gerenciador. Manter o adaptador de reconhecimento em `src/texto_to_audio/asr.py`, com operações para verificar instalação e modelo, carregar o diretório de pesos aprovado e iterar segmentos. Injetar o adaptador nos testes, seguindo o padrão de motor simulado já usado na síntese.

O modelo deve vir de um catálogo controlado pela aplicação. O comando de provisionamento baixa uma revisão específica para uma pasta temporária, verifica integridade por manifesto e promove o diretório completo. Usar bloqueio entre processos para downloads simultâneos. Na inferência, abrir o caminho local e impedir downloads implícitos. Modelo ausente ou incompleto deve aparecer em `doctor` e na interface com a ação necessária para prepará-lo.

## 4. API, persistência e concorrência

Introduzir `Job.kind` com valores `tts` e `stt` e padrão `tts` ao ler registros antigos. Incluir o campo no detalhe, no resumo e nos eventos. Preservar os campos e a semântica da criação atual de síntese. Acrescentar uma rota de criação específica para áudio e usar as rotas de acompanhamento existentes para ambos os tipos.

| Contrato web proposto | Resultado |
|---|---|
| `POST /api/transcriptions` | Multipart com um `file` obrigatório e `options` JSON opcional. Exemplo: `{"language":"pt","formats":["txt","srt","vtt","json"]}`. Resposta 202 com `id`, `kind:"stt"` e estado inicial após aceitar e persistir o upload. |
| `GET /api/capabilities` | Acrescentar `stt` com habilitação, disponibilidade, motivo, idiomas/modo automático, extensões, limites e modelo configurado. A rota deve consultar o estado sem carregar os pesos em memória. |
| `GET /api/jobs`, detalhe e `/events` | Histórico misto, filtro opcional por tipo e mesmos estados atuais. SSE envia etapa e progresso. Ao reconectar, consultar o detalhe e retomar eventos ou polling. |
| Cancelamento, exclusão, `/files/{name}` e `/zip` | Reusar as rotas atuais. Permitir apenas arquivos registrados no job. Compactar entregáveis finais. Tratar exclusão durante execução aguardando liberação de arquivos pelo worker, inclusive no Windows. |
| `GET /api/jobs/{id}/audio` | Servir uma cópia de escuta compatível com o navegador e com requisições Range. Gerá-la da mesma faixa e com a mesma origem temporal do PCM. Guardá-la na pasta do job, fora do mapa de downloads e do ZIP. |
| `GET /api/jobs/{id}/transcript` | Ler o JSON canônico de um job STT concluído. Retornar 409 enquanto estiver em processamento e 404 para ID inexistente. O resultado web pode apontar para essa rota independentemente dos formatos de download escolhidos. |

**Erros.** Propor 413 para excesso de bytes, 415 para tipo de entrada fora do catálogo, 422 para opções inválidas, 429 para fila cheia e 503 para serviço de transcrição indisponível. Após o 202, falhas descobertas pelo worker, como ausência de faixa, duração excedida, falha de decodificação ou disco cheio, encerram o job em `error`. Enviar código estável e mensagem legível no detalhe e por SSE. Limpar uploads interrompidos antes da aceitação.

**Execução.** O gerenciador continuará sendo dono dos estados `queued → running → done/error/cancelled`. Para STT, despachar o reconhecimento em processo filho do serviço, compatível com `spawn` no Windows. Começar com um modelo carregado por execução e medir o custo. A chamada nativa pode demorar a devolver segmentos. Verificar o sinal de cancelamento entre segmentos e encerrar o processo filho após um prazo de tolerância. Aplicar o mesmo controle aos subprocessos de mídia. O gerenciador só confirma a transição terminal depois que cessarem as escritas.

**Limites.** Honrar `TTA_MAX_JOBS` como teto global no servidor e admitir no máximo uma transcrição ativa por padrão. Selecionar trabalhos elegíveis antes de ocupar uma thread para que uma fila de transcrições não impeça uma síntese de começar quando houver vaga. Reservar capacidade de fila antes de gravar um upload grande e devolvê-la em toda saída. Cada processo CLI ou watcher consome recursos próprios. Dimensionar a soma no host. Operar a web com um único processo Uvicorn por diretório de jobs enquanto a fila e os sinais de cancelamento residirem em memória.

**Persistência e recuperação.** Gravar resultados em área temporária do job no mesmo volume, promover arquivos fechados e só então publicar `files` e `done` no JSON. Ao reiniciar, aplicar a regra atual de marcar como interrompidos os jobs em andamento e coletar temporários órfãos. Um reenvio cria novo ID. Serializar atualização, cancelamento e exclusão por job para evitar recriação de pastas excluídas. Aplicar a retenção atual aos áudios, textos, arquivos de escuta e ZIP.

### Exemplo de saída

Exportar TXT em UTF-8 para leitura contínua e SRT/WebVTT para legendas. Adotar JSON versionado como representação persistente para o player, mesmo quando o usuário escolher apenas TXT para baixar. O detalhe do job deve indicar onde a interface lê esse JSON, sem obrigar sua inclusão no ZIP.

```json
{
  "schema_version": 1,
  "language": "pt",
  "duration": 4.2,
  "speech_detected": true,
  "segments": [
    {"start": 0.8, "end": 3.6, "text": "Bom dia. Vamos começar a reunião."}
  ]
}
```

Medir tempos em segundos a partir do início da faixa decodificada, com arredondamento apenas na exportação. Usar os tempos observados pelo motor. O relatório registra modelo e revisão, idioma solicitado e resolvido, duração do áudio e tempos de decodificação, inferência e exportação. Manter a transcrição extensa fora dos eventos SSE e do histórico resumido.

## 5. Fluxo da interface

1. No topo de [index.html](../src/texto_to_audio/web/static/index.html), oferecer os modos **Texto para áudio** e **Áudio para texto**. Manter o rascunho e o preset de síntese ao trocar de modo. Separar preferências de reconhecimento das chaves já usadas em `localStorage`.
2. No formulário de áudio, oferecer seletor de arquivo, arrastar e soltar, idioma, formatos e botão **Transcrever**. Mostrar nome, tamanho e limites vindos de `capabilities.stt`. Se faltar o modelo ou um binário, mostrar a causa e o comando correspondente ao ambiente. Preservar a navegação e o uso da síntese.
3. Durante o envio, mostrar bytes enviados se o navegador os fornecer. Depois do 202, mostrar fila, preparação, reconhecimento e exportação. Durante a inferência, estimar progresso pelo último tempo reconhecido dividido pela duração. Usar indicador indeterminado quando faltar duração confiável. Oferecer cancelamento e permitir reabrir o job pelo histórico.
4. No resultado STT, mostrar player, idioma, texto, botão **Copiar**, segmentos com tempo e downloads. Clicar ou pressionar Enter em um segmento busca o ponto no player. Adaptar `segments` ao componente visual e manter o leitor atual de `sentences/chapters` para TTS. Usar o ID do job para descartar respostas atrasadas ao alternar de resultado.
5. Identificar o tipo de cada item no histórico. Exibir “Nenhuma fala detectada” para silêncio e motivo específico para falha. Renderizar transcrições como texto. Testar foco, teclado, progresso anunciado com moderação, contraste e tela estreita. Guardar somente preferências no navegador.

## 6. Configuração e operação

Valores abaixo são **padrões iniciais propostos** para homologação. Usar a precedência opção explícita do job, configuração do ambiente e padrão do aplicativo. Controles administrativos de recurso, como diretórios, concorrência e limites, pertencem ao operador.

| Variável | Padrão proposto | Uso |
|---|---|---|
| `TTA_STT_ENABLED` | `false` | Ativa pedidos de transcrição. A web deve iniciar mesmo quando o extra estiver ausente. |
| `TTA_STT_MODEL` | `small` multilíngue | Identificador do catálogo com revisão aprovada. |
| `TTA_STT_MODELS_DIR` | `<TTA_DATA_DIR>/stt-models` | Pesos persistentes. No Compose, usar `/data/stt-models`. |
| `TTA_STT_LANGUAGE` | `pt` | Aceitar idioma suportado ou `auto`. |
| `TTA_STT_MAX_SECONDS` | `3600` | Teto de duração por arquivo, inclusive para CLI e watcher. |
| `TTA_STT_MAX_JOBS` / `TTA_STT_QUEUE_SIZE` | `1` / `4` | Inferências simultâneas e transcrições web aguardando. |
| `TTA_STT_TIMEOUT_SECONDS` | `7200` | Tempo máximo de processamento após sair da fila. Calibrar no hardware alvo. |

Reusar `TTA_MAX_UPLOAD_MB` (hoje 50 para upload web), `TTA_JOB_TTL_DAYS`, `TTA_FFMPEG` e `TTA_FFPROBE`. Impor limites positivos e registrar configurações inválidas no diagnóstico. Uma hora de PCM mono a 16 kHz e 16 bits ocupa aproximadamente 115 MB decimais. Reservar espaço também para entrada, cópia de escuta, exportações e jobs concorrentes. Medir RAM por processo com o modelo carregado antes de elevar a concorrência.

### Roteiro de instalação e verificação após a implementação

| Ambiente | Preparação proposta |
|---|---|
| Windows com PowerShell | Na raiz do projeto, criar a venv com `python -m venv .venv` e ativar com `.\.venv\Scripts\Activate.ps1`. Definir `$env:TTA_STT_ENABLED = 'true'`. Se a ativação estiver bloqueada, chamar diretamente os executáveis em `.venv\Scripts`. |
| Windows com CMD | Ativar com `.venv\Scripts\activate.bat` e definir `set TTA_STT_ENABLED=true`. |
| Linux/macOS com Bash ou Zsh | Criar com `python3 -m venv .venv`, ativar com `source .venv/bin/activate` e definir `export TTA_STT_ENABLED=true`. |
| Docker Compose | Propor o argumento de build `WITH_STT`, desativado por padrão, para instalar o extra. Encaminhar o argumento no Compose e documentá-lo no `.env.example`. Definir `WITH_STT=true` e `TTA_STT_ENABLED=true` no `.env`. Garantir escrita no volume pelo UID da aplicação. |

**Instalação local.** Com a venv ativa, instalar `python -m pip install -e ".[all,stt]"`. Conferir `ffmpeg -version` e `ffprobe -version` no terminal que executará o servidor. Baixar o modelo uma vez com o comando proposto `tta download-model small`, rodar `tta doctor` e iniciar `tta serve`. No Windows, reiniciar o servidor após corrigir o PATH. O diagnóstico deve diferenciar binário ausente, pacote Python ausente, modelo incompleto e operação desativada.

**Docker.** Executar `docker compose build web`, provisionar com `docker compose run --rm web tta download-model small` e iniciar com `docker compose up -d`. Conferir `docker compose exec web tta doctor` e `/api/capabilities`. O download ocorre no volume compartilhado e pode ser preparado antes de desconectar a máquina. Manter um teste da imagem com a rede desabilitada e os pesos provisionados.

**CLI proposta.** `tta transcribe reuniao.m4a --lang pt --formats txt,srt,vtt,json -o saida/reuniao` deve usar o mesmo pipeline da API e escrever em diretório exclusivo. Em colisão com uma saída existente, solicitar outro destino por meio de erro acionável. Retornar 0 para sucesso (incluindo silêncio), 2 para argumentos inválidos e 1 para falha operacional. Interrupção pelo usuário deve liberar processos e temporários.

**Pasta monitorada.** Propor `tta watch --mode stt data/entrada-stt -o data/saida-stt` e um serviço Compose opcional `watcher-stt` com perfil próprio. Ler idioma e formatos do JSON de mesmo nome. Esperar estabilização do arquivo, reivindicá-lo por renomeação antes de processar e mover o original para `processados` ou `falhas` com motivo. Documentar recuperação de arquivos reivindicados após queda. Usar uma única instância por pasta e destinos exclusivos em reenvios. O operador deverá definir retenção própria para os arquivos arquivados pelo watcher e para as saídas da CLI.

**Privacidade e diagnóstico.** A API atual tem histórico compartilhado e opera sem login. Manter uso local por padrão e documentar controle de acesso no proxy para instalações compartilhadas. Antes de exposição multiusuário, exigir autorização por job para detalhes, áudio, SSE, ZIP e exclusão. Usar IDs e códigos de erro nos logs. Registrar duração, tempo de fila, tempo de inferência e espaço usado, preservando o conteúdo das gravações e o texto fora dos logs. Descartar a entrada web ao fim do processamento após gerar a cópia de escuta. A exclusão e o TTL devem remover também essa cópia. Na recuperação de disco cheio, liberar jobs expirados e reenviar a partir do arquivo original.

## 7. Sequência de entrega e critérios de aceite

| Etapa | Entrega | Como decidir se pode avançar |
|---|---|---|
| 1. Viabilidade | Protótipo isolado com `small`, CPU e um conjunto autorizado de gravações pt-BR com transcrição humana. Incluir fala limpa, ruído, sotaques, silêncio e pausas longas. | Medir taxa de erro de palavras (WER), desvio dos tempos contra amostras anotadas, RAM máxima e razão tempo de processamento/duração. Registrar hardware, revisão do modelo e metas aprovadas antes de liberar a feature. |
| 2. Núcleo e CLI | Adaptador, validação de mídia, exportadores, catálogo, instalação e diagnóstico. | Testes unitários determinísticos com motor simulado e FFmpeg real. Testar formatos, contêiner sem áudio, entrada truncada, excesso de duração, silêncio e nomes com espaços e acentos. Executar ao menos uma transcrição offline com o modelo real. |
| 3. API e jobs | Contrato multipart, agendamento, persistência, SSE, cancelamento e descarte de dados. | Testar simultaneamente TTS e STT, fila cheia, upload interrompido, cancelamento em fila e em inferência, exclusão, reinício e TTL. Carregar um `job.json` antigo e baixar seus arquivos. Verificar consistência entre JSON, SRT e VTT. |
| 4. Frontend | Dois modos, histórico, player, cópia e exportação. | Pelo navegador, enviar mídia, recarregar durante a execução, abrir o resultado, ouvir a partir de um segmento e baixar o ZIP. Repetir o fluxo atual de síntese. Verificar teclado, celular e modo indisponível. |
| 5. Distribuição | Extra Python, imagem opcional, watcher, exemplos de configuração e documentação operacional. | Rodar a suíte TTS atual, a suíte STT e os testes de instalação em Windows e Linux. Validar macOS antes de declarar suporte nativo. No Docker, testar volume novo, volume existente, rede desabilitada após provisionamento e reinício dos dois fluxos. |

Manter os testes comuns e o lint na CI existente. Acrescentar testes com motor simulado à matriz de Python e deixar os testes com pesos reais em uma etapa específica com revisão e cache controlados. A versão só fica pronta para uso quando passar pelo fluxo completo com uma gravação real, atender às metas da etapa 1 e demonstrar que o operador consegue instalar, diagnosticar, cancelar e remover uma transcrição.

**Ativação e reversão.** Liberar inicialmente por adesão. Para desativar, interromper a admissão de STT, drenar ou cancelar os jobs ativos, desligar o watcher de áudio e reiniciar com `TTA_STT_ENABLED=false`. Manter a consulta e a exclusão dos resultados concluídos nessa versão. Antes de voltar para um binário antigo, fazer cópia do diretório de jobs e isolar os registros `kind=stt` para impedir que o leitor antigo os apresente como narrações. Testar a restauração de um histórico misto durante a homologação.

## 8. Estado da implementação

### Etapas

| Etapa | Situação |
|---|---|
| 1. Viabilidade | **Em andamento.** Primeira gravação real medida (reunião com duas pessoas, 2 min 37 s, AAC mono 16 kHz, `--lang pt`): WER de 10,4 % em 318 palavras, ou 7,9 % tratando "tá/está" e "pra/para" como iguais. A razão de processamento foi 0,26, a RAM máxima ficou em 698 MB e a mediana do desvio dos inícios em 0,3 s. Hardware: AMD64 com 16 CPUs, Windows 11, modelo `small` na revisão `536b066`. Faltam ruído, sotaques e pausas longas, e as metas aprovadas. `scripts/avaliar_stt.py` faz a medição. |
| 2. Núcleo e CLI | Entregue. Transcrição offline com o modelo real verificada no Windows com fala sintética (Piper). |
| 3. API e jobs | Entregue, com testes de fila cheia, upload interrompido, cancelamento, exclusão, reinício, TTL e `job.json` antigo. |
| 4. Frontend | Entregue. Fluxo verificado em Chromium, incluindo recarga, teclado e largura de 375 px. Falta testar com leitor de tela, em celular real e a medição de contraste. |
| 5. Distribuição | Código e configuração entregues. **Pendente:** build e testes Docker, execução da CI, Linux e macOS. |

### Ajustes em relação à proposta

- **Dependências.** O extra `stt` limita `huggingface-hub` a `<1`: a série 1.x e posteriores puxam `click>=8.4`, incompatível com o gTTS.
- **Tempos.** A detecção de voz sozinha deslocava o fim de um segmento para depois de um silêncio longo (14,2 s em vez de 2 s no teste). A entrega usa tempos por palavra e divide em vãos de 2 s.
- **Cópia de escuta.** O codificador AAC padrão do FFmpeg 9.1 entrou em laço sem fim com fala em 16 kHz seguida de silêncio. É usado `-aac_coder fast`.
- **Tempos fora do limite.** Um fim um pouco além da duração é ajustado, em vez de reprovar o job.
- **Ativação.** `TTA_STT_ENABLED` controla a web e a pasta monitorada; `tta transcribe`, por ser um pedido explícito, funciona sem ela.

### Pontos a decidir

- `TTA_MAX_UPLOAD_MB=50` é menor que uma hora de áudio em quase todos os formatos, apesar de `TTA_STT_MAX_SECONDS=3600`.
- Registros `stt` dividem `data/jobs` com os `tts`, então voltar a uma versão antiga exige o passo manual descrito em `TRANSCRICAO.md`. Uma pasta separada evitaria o passo.
