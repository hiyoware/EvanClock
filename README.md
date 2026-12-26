# EvanClock

**Español** · [English](#english)

Reloj, cronómetro, temporizador y alarma dentro de tu terminal en Linux.

Hecho por mí, inspirado en la serie de anime japonés *Neon Genesis Evangelion*.

![Captura de EvanClock](screenshot.png)

## Requisitos

- Linux x86-64
- [kitty](https://sw.kovidgoyal.net/kitty/) o [Ghostty](https://ghostty.org/)
- El ejecutable está compilado en Debian 12 y probado en CachyOS.

## Descargar y abrir

Descarga `evanclock` desde la sección **Releases** y ejecuta esto en la carpeta donde lo guardaste:

```sh
chmod +x evanclock
./evanclock
```

La primera línea da permiso para ejecutar el archivo. La segunda lo abre.

## Controles

| Tecla | Acción |
|---|---|
| `1` | Reloj. Púlsala otra vez para cambiar entre 12h y 24h |
| `2` | Cronómetro. `Espacio` inicia y pausa |
| `3` | Temporizador. Las flechas ponen el tiempo, `Espacio` inicia y pausa |
| `4` | Alarma. Las flechas ponen la hora, `Espacio` confirma |
| `H` | Ayuda |
| `Esc` | Cierra la ayuda, o sale |
| `q` | Salir |

El temporizador y la alarma solo suenan mientras EvanClock está abierto.

## Limitaciones conocidas

- En ventanas grandes o a pantalla completa puede consumir mucho procesador. Se recomienda usarlo en ventanas pequeñas.
- WezTerm no es compatible.

## Créditos

Inspirado en el temporizador de *Neon Genesis Evangelion*. Es un proyecto de fans, no oficial y sin fines comerciales, sin afiliación ni respaldo de los titulares de los derechos. *Neon Genesis Evangelion* y sus diseños pertenecen a sus respectivos dueños.

Fuentes: Shippori Mincho B1 y Arimo, cada una con su propia licencia (ver `fonts/`).

---

<a id="english"></a>

# EvanClock (English)

A clock, stopwatch, timer and alarm that lives inside your Linux terminal.

Made by me, inspired by the Japanese anime series *Neon Genesis Evangelion*.

![EvanClock screenshot](screenshot.png)

## Requirements

- Linux x86-64
- [kitty](https://sw.kovidgoyal.net/kitty/) or [Ghostty](https://ghostty.org/)
- The binary is built on Debian 12 and has been tested on CachyOS.

## Download and run

Download `evanclock` from the **Releases** section, then run this in the folder where you saved it:

```sh
chmod +x evanclock
./evanclock
```

The first line allows the file to run. The second one starts it.

## Controls

| Key | Action |
|---|---|
| `1` | Clock. Press again to switch between 12h and 24h |
| `2` | Stopwatch. `Space` starts and pauses |
| `3` | Timer. Arrow keys set the duration, `Space` starts and pauses |
| `4` | Alarm. Arrow keys set the time, `Space` confirms |
| `H` | Help |
| `Esc` | Close help, or quit |
| `q` | Quit |

The timer and the alarm only ring while EvanClock is open.

## Known limitations

- CPU usage can get very high in large or fullscreen windows. Small windows are recommended.
- WezTerm is not supported.

## Credits

Inspired by the countdown timer from *Neon Genesis Evangelion*. This is an unofficial, non-commercial fan project, not affiliated with or endorsed by the rights holders. *Neon Genesis Evangelion* and its designs belong to their respective owners.

Fonts: Shippori Mincho B1 and Arimo, each under its own license (see `fonts/`).
