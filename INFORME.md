# Informe corto — evanclock

## Fase 1 (completada)

- **Copia de trabajo:** `/home/hiyo/evanclock/` (copia de `/home/hiyo/evanclock-linux-universal/`; la original no se modificó).
- **Renombre:** proyecto/comando/config/docs a `evanclock` (`evanclock.py`, `evanclock.spec`, `install.sh`, README). Diseño sin cambios.
- **Notificaciones:** `notify-send` reemplazado por D-Bus directo con **Jeepney** (`org.freedesktop.Notifications.Notify`) incluido en el paquete.
- **Empaquetado:** PyInstaller en contenedor **Debian 12** (`python:3.11-slim-bookworm`) con Python, Pillow, Jeepney, fuentes y datos (`fonts/`).
- **StaticX:** aplicado al ejecutable final (ELF x86-64, enlazado estáticamente).
- **Detección de gráficos:** si la terminal no confirma protocolo Kitty, muestra modo texto y explica qué terminales sirven (Kitty y Ghostty).
- **Instalador:** `install.sh` descarga desde GitHub Releases, verifica SHA256 e instala en `~/.local/bin/evanclock` sin root. Variables `GITHUB_USER`/`GITHUB_REPO` al inicio (placeholder).
- **README:** requisitos, instalación por curl, uso y desinstalación. Terminales probadas indicadas: **solo Kitty y Ghostty**. WezTerm no se anuncia como compatible.

## Artefactos
- Ejecutable: `release/evanclock-linux-x86_64` (y `dist/evanclock`)
- SHA256: `release/evanclock-linux-x86_64.sha256`
- Instalador: `install.sh`
- README: `README.md`

## Pruebas (probado de verdad)

Ejecutable final (StaticX) probado en contenedores Docker (Linux x86-64), con `--version` y `--preview` (render real con Pillow/fuentes, PNG generado):
- Debian 11 (slim): OK
- Debian 12 (slim): OK
- Ubuntu 22.04: OK
- Ubuntu 24.04: OK
- Fedora (latest): OK
- Arch Linux (latest): OK
- Alpine (latest): OK (musl)
- Debian 10 (slim, distribución antigua): OK
- CentOS 7 (antigua): OK
- NixOS (`nixos/nix`): OK

Instalación: `install.sh` probado localmente (servidor HTTP simulado): descarga, verifica SHA256 e instala en `~/.local/bin`; binario instalado ejecuta `--version`. Sintaxis `sh -n` OK.

## No probado / limitaciones
- **Vista gráfica en cada terminal real** no se probó dentro de contenedores (no hay Kitty/Ghostty/GUI). Se probó el binario/render/arranque; la compatibilidad gráfica se declara solo para Kitty y Ghostty.
- CPU en sesión gráfica real no medida en este empaquetado; la optimización de cifras guardadas se conservó del código base.
- No se publicó/subió nada.

## Fase 2 (evaluada, sin añadir protocolos)

- **Protocolos detectados por el código:** solo Kitty graphics (`detect_protocol`: consulta kitty graphics + DA1; si no confirma -> modo texto). No hay Sixel ni iTerm2.
- **Sixel:** evaluado y **no añadido**. Sixel no reutiliza imágenes por identificador/placement como Kitty; este reloj actualiza dígitos (CHRO/TEMP cada centésima) y alterna alarma 0,5 s. Con Sixel habría que reenviar píxeles por actualización, lo que dispara bytes/CPU (contrario al objetivo y a la optimización actual). Riesgo alto de consumo y parpadeo; no cumple “mismo aspecto sin disparar CPU”.
- **iTerm2 inline images:** evaluado y **no añadido**. Tampoco ofrece el mismo modelo de placements/IDs reutilizables que usamos; requeriría reenviar imágenes por cambio. Soporte en terminales Linux variable; no se verificó funcionamiento visual real aquí. No se añadió para no romper Kitty/Ghostty.
- **Resultado:** no se alteró lo que funciona en Kitty y Ghostty. Ningún protocolo nuevo agregado por no cumplir criterio de rendimiento/compatibilidad verificable.
