![ASCII Player](docs/banner.png)

# ASCII Player

[![Python 3.13](https://img.shields.io/badge/Python-3.13-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![Probado en Windows](https://img.shields.io/badge/probado_en-Windows-0078D4)](#instalación)
[![Licencia: MITNC-1.0](https://img.shields.io/badge/licencia-MITNC--1.0-red)](LICENSE)

Convierte videos en arte ASCII a todo color y en tiempo real. Cada frame se dibuja solo con caracteres de texto.

- Reproduce archivos, links de YouTube y otros sitios, vivos y la webcam.
- Arma listas con carpetas, playlists o un archivo de texto.
- Tiene sonido sincronizado, estilos de color y contornos.
- Exporta el resultado a MP4.

![Montañas nevadas bajo un cielo celeste, dibujadas con caracteres de colores](docs/captura.png)

*Hecho con [Mountain Landscape With Snow](https://www.youtube.com/watch?v=PavYAOpVpJI), de Free HD videos - no copyright ([CC BY](https://creativecommons.org/licenses/by/3.0/)), convertido a ASCII.*

## Requisitos

- Python 3.13. `pygame` todavía no tiene paquete listo para 3.15.
- [uv](https://docs.astral.sh/uv/) para crear el entorno.
- [ffmpeg](https://ffmpeg.org/) en el `PATH`, para el sonido, la exportación y los links. Sin él, los archivos se reproducen mudos.
- Node, Deno o Bun, solo para los links de YouTube.

## Instalación

```powershell
git clone https://github.com/sebamar88/ascii-player.git
```

```powershell
cd ascii-player
```

```powershell
uv venv --python 3.13 .venv
```

```powershell
uv pip install -r requirements.txt
```

## Uso

El programa recibe un video, un link, una carpeta, una lista `.txt` o el número de una cámara:

```powershell
.venv\Scripts\python ascii_player.py "video.mp4"
```

Sin nada, abre una ventana vacía. Ahí podés soltar un video, una carpeta o un `.txt`, o pegar un link con `Ctrl+V`.

En Windows también funciona sin terminal: hacé doble clic en `ascii_player.bat` o soltale encima un video, una carpeta o un `.txt`.

### Webcam

```powershell
.venv\Scripts\python ascii_player.py 0
```

Si tenés más de una cámara, probá con `1` o `2`. La imagen sale espejada y sin sonido.

### Links

Van siempre entre comillas:

```powershell
.venv\Scripts\python ascii_player.py "https://www.youtube.com/watch?v=PavYAOpVpJI"
```

El video se descarga entero antes de empezar, en 720p si está disponible, a una carpeta temporal que se borra al salir.

| Funcionan | No funcionan |
|---|---|
| YouTube: videos, playlists y vivos | Sitios con DRM, como Netflix, Crunchyroll o Disney+ |
| Links directos a un archivo (`.mp4`, `.webm`) y `.m3u8` | Videos privados o que piden iniciar sesión, como muchos de Vimeo |
| [Sitios que soporta yt-dlp](https://github.com/yt-dlp/yt-dlp/blob/master/supportedsites.md), como Dailymotion, Twitch o Archive.org | Páginas donde yt-dlp no encuentra un video |

Cada sitio tiene sus términos. Los de YouTube no permiten descargar videos sin autorización: usá los tuyos o los que tengan una licencia que lo permita, como el del ejemplo (Creative Commons).

### Vivos

Se abren con su link, como cualquier video, pero se ven en directo y sin descargarlos:

- Tienen unos segundos de retraso y llegan hasta 480p y 30 fps.
- La pausa corta la conexión. Al reanudar, vuelven al momento actual.
- No se pueden saltar con `←` y `→`, ni exportar.
- Si el sitio separa la imagen del sonido, se ven mudos.

### Listas

```powershell
.venv\Scripts\python ascii_player.py "D:\Videos\MiSerie"
```

- **Carpeta:** toma sus videos en orden, con `Episodio 2` antes que `Episodio 10`. No entra en subcarpetas.
- **Playlist de YouTube:** sirve su link, o el de un video dentro de ella (`watch?v=...&list=...`), que empieza por ese video. De los mixes automáticos, que no tienen fin, toma los primeros 50.
- **Archivo `.txt`:** una ruta, carpeta o link por línea. Las rutas relativas parten de la carpeta del archivo:

```text
# Las líneas con # se ignoran
Episodio 1.mp4
D:\Videos\Pelicula.mkv
https://www.youtube.com/watch?v=PavYAOpVpJI
```

La lista aparece en pantalla al abrirla y se oculta a los 4 segundos de empezar el primer video. Con `L` la volvés a ver.

Al terminar un video sigue el próximo, y después del último vuelve al primero. Los que no se pueden abrir se saltean. Los links se descargan recién cuando les toca, y se borran al pasar al siguiente. Un video solo, sin lista, se repite.

### Exportar a MP4

```powershell
.venv\Scripts\python ascii_player.py "video.mp4" --export "salida.mp4"
```

Guarda el resultado con intro y sonido, en hasta 1920×1080. Exporta un video por vez, desde un archivo o un link. Si el archivo de salida ya existe, no lo sobrescribe.

### Opciones

| Opción | Qué hace |
|---|---|
| `--export SALIDA.mp4` | Guarda el resultado en vez de reproducirlo |
| `--font-size N` | Tamaño de letra, de 4 a 40 (por defecto 10). Más chico da más detalle y exige más al equipo |
| `--style ESTILO` | `color`, `matrix`, `amber` o `mono` |
| `--chars "TEXTO"` | Caracteres con los que dibujar, en cualquier orden. Ejemplo: `" .:█"` |
| `--edges` | Marca los contornos con `\|`, `/`, `_` y `\` |

### Teclas

| Tecla | Acción |
|---|---|
| `Espacio` | Pausa |
| `←` / `→` | Retroceder o avanzar 5 segundos |
| `N` / `P` | Siguiente o anterior de la lista |
| `L` | Mostrar u ocultar la lista. Se elige con `↑` `↓` y `Enter` |
| `Ctrl+V` | Abrir el link copiado |
| `↑` / `↓` | Volumen |
| `M` | Silenciar |
| `F` | Pantalla completa |
| `+` / `-` | Agrandar o achicar la letra |
| `S` | Cambiar de estilo |
| `E` | Activar o desactivar los contornos |
| `R` | Repetir la intro |
| `Esc` / `Q` | Salir. `Esc` primero cierra la lista o deja la pantalla completa |

## Cómo funciona

1. **OpenCV** lee cada frame y lo reduce a una grilla con una celda por carácter. Después aplica sharpening para recuperar detalle.
2. **NumPy** elige el carácter de cada celda según su brillo. Hay 16 niveles, ordenados por la cantidad de tinta real de cada carácter en la fuente.
3. **El dithering Bayer 8×8** suaviza los degradados. Su patrón está fijo a la grilla, así que una imagen quieta no parpadea.
4. **Pygame** muestra el resultado y reproduce el sonido. Durante la intro, los caracteres aparecen de arriba hacia abajo.

El video sigue al audio para mantenerse sincronizado. Si el equipo no llega a dibujar todos los frames, se saltean los atrasados.

Los links los resuelve **yt-dlp**. El audio y los vivos los decodifica **ffmpeg**.

## Problemas comunes

- **`Cannot read video: 0`**: cerrá otras aplicaciones que usen la cámara. En Windows, revisá también el permiso en Configuración > Privacidad y seguridad > Cámara.
- **`No sound: ffmpeg not found on the PATH`**: instalá ffmpeg y abrí una terminal nueva.
- **`No sound: Stream map '' matches no streams`**: el video no tiene pista de audio.
- **`Cannot download: ...`**: el mensaje incluye el motivo. Si antes funcionaba, el sitio cambió. Actualizá la herramienta de descarga con `uv pip install -U "yt-dlp[default]"`.
- **`The clipboard has no link`**: lo copiado tiene que ser solo el link, empezando con `http://` o `https://`.
- **`--chars has characters this font cannot draw`**: la fuente no tiene alguno de esos caracteres. Probá con otros.
- **Va a los saltos**: usá una letra más grande con `+` o apagá los contornos con `E`.

## Tests

Necesitan `ffmpeg` y `ffprobe`. Tardan alrededor de un minuto y se pueden correr a la vez. No usan internet, no abren ventanas ni reproducen sonido:

```powershell
.venv\Scripts\python test_ascii_player.py
```

```powershell
.venv\Scripts\python test_playlist.py
```

## Licencia

[MIT + NO CLAUDE (MITNC-1.0)](LICENSE): permisos como los de MIT, incluido el uso comercial, para todos excepto Anthropic, PBC y sus afiliadas. El texto original está en [the-shop/mitnc](https://github.com/the-shop/mitnc).
