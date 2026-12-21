# Serviço intermediário Edge-TTS da Jornada de Bia

Este serviço recebe texto da aplicação web e devolve áudio MP3 gerado pelo pacote Python `edge-tts`. **Não é uma API oficial da Microsoft**: `edge-tts` utiliza uma interface de serviço online que pode mudar, impor limites ou deixar de funcionar. Não prometa uso ilimitado ou disponibilidade garantida.

## Implantação

Implante esta pasta em um serviço que aceite Docker (ou Python 3.12) e exponha HTTPS. Configure a variável `TTS_ALLOWED_ORIGINS` com a origem exata do site da Jornada, por exemplo `https://SEU-USUARIO.github.io` (substitua pela origem real; não use caminho de repositório). O curinga `*` é ignorado: sem lista HTTPS válida, as origens padrão são `https://jornada-de-bia-piloto.onrender.com` e `https://rafaelrmayer.github.io`. **Antes do merge que aciona deploy automático**, incluir a origem definitiva e quaisquer outros clientes autorizados na variável do Render. O serviço não armazena texto/áudio intencionalmente. O provedor de voz recebe o texto enviado para síntese; evite enviar dados pessoais sensíveis.

Depois de implantado, confira `https://SEU-SERVICO/health` e configure no app o endereço base `https://SEU-SERVICO`, sem `/api/tts`. A aplicação chama `POST /api/tts` com JSON `{"text":"Olá, Bia!","voice":"pt-BR-FranciscaNeural","rate":-8,"pitch":0}` e espera `audio/mpeg`.

## Limites de segurança

- Limite de texto: 1.200 caracteres por chamada.
- Somente vozes `pt-BR` compatíveis com o padrão `Neural`.
- Limite de corpo de 32 KiB (inclusive transferência em chunks) e até 5 s para leitura.
- Síntese de até 15 s e áudio de até 4 MiB; no máximo quatro sínteses simultâneas por processo.
- Janela móvel de 60 s: 60 solicitações por cliente e 180 no total por processo. Resposta 429 quando os limites são atingidos. Os contadores voláteis usam resumo HMAC com chave aleatória por processo em vez de reter IP bruto; entradas ociosas são descartadas na próxima admissão depois de 60 s. Nenhum texto ou áudio é guardado pelo limitador.
- CORS HTTPS restrito. O proxy de hospedagem pode compartilhar uma identidade de rede entre usuários; monitorar falsos bloqueios com dados fictícios. Não confiar diretamente no X-Forwarded-For informado pelo cliente.
- Os limites atuais são por processo e não substituem autenticação, proteção de borda ou limitador distribuído. Logs técnicos da infraestrutura e regras do fornecedor continuam sujeitos às condições próprias.
- O CORS não é autenticação; não exponha serviço sem proteção contra abuso.
- Verifique os termos e a disponibilidade do provedor antes de uso público.

## Testes antes do deploy

Na pasta `edge-tts-service`, instalar as dependências e `httpx` para testes; executar `python -m unittest -v test_relay.py`. Os testes substituem o provedor por áudio fictício, não fazem chamadas externas. Após configurar as origens e revisar o PR, testar a voz Francisca com frases fictícias e a continuação da voz local em caso de falha do serviço. Evitar teste de carga no serviço publicado.
