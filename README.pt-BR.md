# FF7: The First Soldier — Preservação Offline para Meta Quest 3 (VR)

> **Idioma:** [English](README.md) | Português (Brasil)

[![Licença: GPL v3](https://img.shields.io/badge/License-GPLv3-blue.svg)](LICENSE)
[![Plataforma: Meta Quest 3](https://img.shields.io/badge/Platform-Meta%20Quest%203%20(OpenXR)-1c1e20.svg)](#requisitos)
[![Versão do jogo: 1.0.28](https://img.shields.io/badge/Game%20version-1.0.28%20(UE%204.25)-informational.svg)](#início-rápido)

Pipeline de build, módulo VR e servidor local que permitem rodar *Final Fantasy VII: The First Soldier*
(`com.square_enix.android_googleplay.ff7fsww`, versão **1.0.28**) nativamente no **Meta Quest 3** depois
do desligamento dos servidores oficiais, em janeiro de 2023. As partidas são exibidas em VR estéreo 6DoF;
os menus, numa tela 2D. Um servidor local em Python responde às requisições que os servidores oficiais
atendiam (conta, lobby, loja, resultados das partidas).

> ### Aviso legal
> - Este projeto **não é afiliado nem endossado pela Square Enix / Ateam** (*not affiliated with or
>   endorsed by Square Enix / Ateam*).
> - Este repositório **não contém arquivos, scripts nem chaves do jogo** (*contains no game files, scripts
>   or keys*). Alterações nos scripts do jogo ficam como diffs (`patches/lua/*.patch`), aplicados no seu
>   computador sobre a sua própria cópia.
> - É preciso ter o seu próprio backup da versão **1.0.28** (ver [Início rápido](#início-rápido)).
> - Projeto de preservação sem fins lucrativos, sob a licença [GPL-3.0](LICENSE).

<p align="center">
  <img src="docs/images/screenshot-01.jpg" width="49%" alt="Esquadrão no helicóptero antes do salto">
  <img src="docs/images/screenshot-02.jpg" width="49%" alt="Partida de Battle Royale em Midgar">
</p>
<p align="center">
  <img src="docs/images/screenshot-04.jpg" width="98.5%" alt="Sephiroth nas favelas de Midgar">
</p>
<p align="center">
  <img src="docs/images/screenshot-05.jpg" width="49%" alt="Seventh Heaven nas favelas de Midgar">
  <img src="docs/images/screenshot-06.jpg" width="49%" alt="Visão em primeira pessoa no VR">
</p>

---

## Início rápido

O jogo é montado num PC com Windows e instalado no headset pelo cabo USB. Ele traz o próprio servidor, que
sobe dentro do jogo no headset e ouve só em `127.0.0.1`; o PC não é necessário para jogar.

1. Baixe ou clone este repositório.
2. Coloque o seu backup da versão **1.0.28** em [`game/`](game/README.md), em um destes formatos:
   - `ff7fs-1.0.28-dlc.zip`, com `PersistentDownloadDir/` (os 35 paks de DLC) e o `ff7fs-1.0.28.xapk` na raiz, ou
   - um backup do NoxPlayer (`.npbk`) da sua instalação 64 bits, convertido nesse arquivo no primeiro build.
3. Baixe as ferramentas portáteis para `runtime/` (uma vez). Estes dois comandos precisam de Python 3
   instalado no PC; os seguintes usam a cópia portátil em `runtime\python\`:
   ```powershell
   python bootstrap\fetch_runtime.py        # Python 3.12, JDK 21, apktool, luac 5.3, Oodle, platform-tools, build-tools
   python bootstrap\fetch_vr_toolchain.py   # Android NDK r27c e o loader OpenXR da Khronos
   ```
4. Monte os APKs e os paks do Quest em `build/`:
   ```powershell
   .\runtime\python\python.exe bootstrap\build_quest.py
   ```
5. Com o headset no cabo USB (modo desenvolvedor ligado), instale o jogo e copie o DLC (uma vez):
   ```powershell
   .\runtime\python\python.exe tools\quest_session.py install
   .\runtime\python\python.exe tools\quest_session.py deploy --dlc
   ```
6. Abra o jogo no headset. O cabo não é mais necessário.

Depois de um novo build, `tools\quest_session.py install --no-obb` atualiza só os dois splits pequenos e
mantém o split `obbassets` de 1,1 GB que já está no headset. O seu perfil e os logs do servidor ficam no
headset, na pasta privada do jogo `files/ff7fs/userdata/`.

### Montando no próprio headset (FF7FS VR Setup)

O app **FF7FS VR Setup** (`quest_prep/`) monta e instala o jogo no próprio headset, sem PC e sem baixar nada:

1. Instale o FF7FS VR Setup pela página da SideQuest, *FF7 The First Soldier VR*, ou monte-o com
   `.\runtime\python\python.exe quest_prep\build_prep_app.py` (depois do passo 3 acima) e instale
   `build\prep\ff7fsvr.apk`.
2. Copie o `ff7fs-1.0.28-dlc.zip` para a pasta `FF7FS` do armazenamento do headset. Um backup do NoxPlayer
   (`.npbk`) da sua instalação 64 bits também serve, no lugar dele: o app lê o jogo e o DLC direto do
   backup, sem criar o zip. Deixe-o lá: uma nova montagem lê o backup de novo.
3. Abra o app, permita o acesso a todos os arquivos e a instalação de apps e toque em
   **Build and install the game**. Leva alguns minutos; a primeira vez também copia o DLC (uns 3 GB).

O app assina o jogo com uma chave própria e guarda uma cópia em `FF7FS/ff7fs-game-key.p12`: guarde-a, porque
atualizar o jogo depende dela. Para atualizar um jogo instalado por um build do PC, coloque antes em `FF7FS/`
a keystore desse build convertida para PKCS#12 (`keytool -importkeystore ... -deststoretype PKCS12`, senha
`android`). O jogo montado pelo app não é `debuggable`, então `quest_session.py deploy` e `run-as` só
funcionam com um build do PC.

---

## Estado e limitações

O que funciona:
- VR nativo com OpenXR (`native_vr/ff7fs_openxr.cpp`): renderização estéreo 6DoF nas partidas a 72 Hz, os
  menus e a HUD 2D originais numa camada separada, tela 2D no título e no lobby e vinheta de conforto.
- Câmeras VR em 1ª e 3ª pessoa, câmera espectadora, mira 6DoF pela mão direita nas lunetas e ponteiro
  laser nos menus. Comandos dos controles Touch Plus e de gamepads Bluetooth em
  [docs/CONTROLS.md](docs/CONTROLS.md) (inglês).
- Lobby, menus e partidas offline, com o mesmo servidor da edição de PC (`emulador-pc-git`; os arquivos
  compartilhados estão em `SHARED_FROM_PCGIT.json`). As partidas usam os bots, chefes e eventos nativos do
  jogo.
- O servidor roda dentro do jogo no headset (`quest_host/`): o CPython oficial para Android o executa numa
  thread do processo do jogo, então ele abre e fecha com o jogo e não abre porta na rede.
- `settings.ini` para gráficos, Laya e opções de jogo, embutido no APK e aplicado a cada deploy.

Limitações:
- Não há multiplayer online pela internet.
- As quantidades ganhas após a partida (XP, Gil, Medalhas Moogle, estrelas do passe) são **estimativas**:
  as fórmulas originais rodavam no servidor oficial e não foram preservadas. Outros dados reconstruídos
  estão marcados como inferidos no código.
- Só a versão 1.0.28 (64 bits) é suportada, e só o Meta Quest 3 foi testado.

Adições que não existiam no jogo original, todas opcionais:
- **Laya**, uma jogadora/companheira de IA (botão no Lobby). No headset ela usa as decisões embutidas no
  servidor; o modelo neural opcional precisa do servidor no PC (`tools/quest_session.py serve`).
- Ornamentos **Buster Sword Mimic** (`settings.ini`, `[Gameplay] buster_sword`).
- **Transformação em herói Legend** ao pousar com as skins de corpo de FF7.
- Tradução para **português do Brasil** (`settings.ini`, `[Gameplay] language`).

---

## Requisitos

| Componente | Requisito |
|---|---|
| **Headset** | Meta Quest 3 com modo desenvolvedor ligado |
| **PC** | Windows 10/11 64 bits, Python 3 para os dois primeiros comandos, ~20 GB livres (`game/`, `runtime/`, `build/`) |
| **Espaço no headset** | ~5 GB livres (jogo e 35 paks de DLC) |
| **Conexão** | Cabo USB para instalar; nenhuma para jogar |

---

## Rede e segurança

- O servidor dentro do jogo ouve só em `127.0.0.1` do headset: nenhuma porta é aberta na rede.
- Para desenvolver o servidor, o jogo pode usar o servidor do PC. O `Start Quest Server.bat` roda
  `tools/quest_session.py serve --lan`, que ouve na rede de casa e avisa o jogo para usá-lo; o
  `tools/quest_session.py deploy` volta para o servidor de dentro do jogo.
- Para esse servidor no PC, o Firewall do Windows precisa de **uma** regra, criada uma vez como administrador. Ela vale só para o
  Python deste repositório, para a porta TCP 18080 e para a rede local:
  ```powershell
  New-NetFirewallRule -DisplayName "FF7FS Quest server (Wi-Fi)" -Direction Inbound -Action Allow -Program "<repo>\runtime\python\python.exe" -Protocol TCP -LocalPort 18080 -RemoteAddress LocalSubnet -Profile Any
  ```
  Crie a regra **antes** da primeira abertura: se o Windows perguntar e você clicar em *Cancelar*, ele cria
  uma regra de bloqueio que vence a de liberação.
- Só pelo cabo: `.\runtime\python\python.exe tools\quest_session.py serve` (ouve em `127.0.0.1` e chega ao
  headset por `adb reverse`; nenhuma porta é aberta).
- Não exponha o servidor à internet.

---

## Estrutura do repositório

| Pasta | No Git | Função |
|---|:---:|---|
| `native_vr/` | Sim | Módulo OpenXR (`ff7fs_openxr.cpp`) e o script de compilação pelo NDK |
| `quest_host/` | Sim | Módulo que instala os paks e roda o servidor dentro do jogo; montagem do Python embutido |
| `quest_prep/` | Sim | FF7FS VR Setup, o app da SideQuest que monta e instala o jogo no headset (Java, ponte JNI para o CPython embutido, `ooz`, editor do manifest binário, DexTool) |
| `patches/` | Sim | Patch de manifest/smali do Quest, patches do `libUE4.so`, `Engine.ini` do Quest, diffs Lua |
| `mods/` | Sim | Módulos Lua escritos para este projeto e os construtores de paks e do catálogo |
| `bootstrap/` | Sim | Download das ferramentas, leitura das chaves, `build_quest.py` |
| `server/` | Sim | Servidor local (cópia de `emulador-pc-git/server/`) |
| `tools/` | Sim | `quest_session.py`, `sync_from_pcgit.py`, `dev_lua.py`, auditoria do repositório |
| `docs/` | Sim | [Controles](docs/CONTROLS.md), [Solução de problemas](docs/TROUBLESHOOTING.md) (inglês) |
| `game/` | Não | O seu backup do jogo |
| `runtime/` | Não | Python, JDK, build-tools do Android, NDK, loader OpenXR, apktool, CPython para Android e o fonte do ooz |
| `build/` | Não | APKs, paks, `catalog.json` e keystore gerados |
| `userdata/` | Não | Save e logs do servidor |

---

## Documentação

Em inglês:
- [ARCHITECTURE.md](ARCHITECTURE.md) — como o build do Quest, o módulo OpenXR e o servidor se encaixam.
- [CONTRIBUTING.md](CONTRIBUTING.md) — fluxo de desenvolvimento, código compartilhado e regras para pull requests.
- [docs/CONTROLS.md](docs/CONTROLS.md) — comandos dos controles Touch Plus e de gamepad.
- [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md) — problemas de instalação, rede e build.

---

## Contribuindo

Contribuições são bem-vindas. Leia o [CONTRIBUTING.md](CONTRIBUTING.md) antes; todo pull request passa
pelo `tools/verify_clean_repo.py`, que impede a entrada de arquivos ou chaves do jogo. O código de servidor
e de build compartilhado com a edição de PC é alterado no `emulador-pc-git` e copiado para cá com
`tools/sync_from_pcgit.py`.

---

## Créditos

- Desenvolvido por **[p3maker](https://github.com/p3maker)**.
- *Final Fantasy VII: The First Soldier* foi desenvolvido pela Ateam Entertainment e publicado pela Square Enix.
- Ferramentas de terceiros baixadas pelos scripts de bootstrap: Python, Eclipse Temurin, build-tools e NDK
  do Android, loader OpenXR da Khronos (Apache-2.0), apktool, Lua 5.3, CPython para Android (PSF-2.0),
  ooz (GPL-3.0) e SIMDe (MIT), cada uma sob a própria licença.

## Licença

Copyright (C) 2026 p3maker. O código-fonte deste repositório está sob a
**GNU General Public License v3.0** — veja [LICENSE](LICENSE).
*Final Fantasy VII: The First Soldier* e todos os nomes, marcas e assets relacionados pertencem à
Square Enix Co., Ltd. e à Ateam Entertainment Inc.
