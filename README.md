# RamDron Metadata Cleaner (media-metadata-cleaner)

Quita de tus fotos y videos los datos ocultos que delatan **dónde, cuándo y con qué** grabaste, antes de subirlos a redes.
Removes the hidden data that tells **where, when and with what** you shot your photos and videos, before you post them.

Hecho por / Made by **RamDron** · [ramdron.com](https://ramdron.com) · [contacto@ramdron.com](mailto:contacto@ramdron.com)

**[Español](#español)** · **[English](#english)**

---

# Español

## Para qué sirve

Cada foto del celular y cada video del dron guardan datos que no se ven: la **posición GPS** exacta, la **fecha y la hora**, la **marca, el modelo y el número de serie** de la cámara, el programa con que lo editaste y, en los videos de DJI, **pistas de telemetría** con los datos del vuelo. Algunas redes los borran al subir y otras no; si compartes el archivo original por WhatsApp como documento, por Drive o en un grupo, viajan completos.

Esta herramienta hace **copias limpias** y comprueba que no quede nada:

- **JPEG:** quita los bloques de datos y copia la imagen byte por byte. **No pierde calidad.** Conserva el giro de la foto y el perfil de color.
- **PNG:** quita los textos, la fecha y el EXIF. La imagen no cambia.
- **HEIC, WEBP y TIFF:** los guarda como JPEG nuevo a calidad 95.
- **Videos (MP4, MOV, MKV y otros):** copia el video y el audio sin recodificar y quita metadatos, capítulos, portada y pistas de datos (GPS y telemetría de DJI, GoPro y celulares).
- **Nombres neutros:** `foto_01.jpg`, `video_01.mp4`. Los nombres originales como `DJI_20260102030405_0001.MP4` o `PXL_20260102_….jpg` traen la fecha.
- **Fecha del archivo:** también cambia la fecha que muestra Windows o macOS, para que no sea la del día que grabaste.
- **Archivos de al lado:** te avisa si junto al video hay un `.SRT` (DJI guarda ahí el GPS de cada cuadro), `.LRF` o `.THM`, para que no los subas.
- **Nunca toca tus originales.** Todo pasa en tu computadora; no sube nada a ningún lado.

## Cómo se usa

### A. En Windows, sin instalar nada (arrastrar y soltar)

1. Descarga `metadata-cleaner.exe` desde [Releases](../../releases/latest).
2. Selecciona tus fotos o videos y suéltalos sobre el `.exe`.
3. Junto a tus archivos aparece la carpeta `sin_metadatos` con las copias limpias.

Para **videos** necesitas además [ffmpeg](https://ffmpeg.org/download.html) instalado (en Windows: `winget install Gyan.FFmpeg`). Las fotos no lo necesitan.

El programa no está firmado (la firma es un certificado de pago). Si Windows muestra «Windows protegió su PC», haz clic en «Más información» y luego en «Ejecutar de todas formas». Si no te da confianza, usa la forma B y lee el código: es un solo archivo.

### B. Con Python (Windows, macOS o Linux)

```
pip install pillow
python metadata_cleaner.py check  carpeta_o_archivos      # qué datos ocultos trae cada archivo
python metadata_cleaner.py clean  carpeta_o_archivos      # copias limpias en «sin_metadatos»
python metadata_cleaner.py clean  fotos -o listas         # elige la carpeta de salida
python metadata_cleaner.py verify listas                  # comprueba que no quede nada
```

Opciones: `--keep-names` conserva los nombres originales; `--lang es` o `--lang en` cambia el idioma de los mensajes. Para fotos HEIC del iPhone: `pip install pillow-heif`.

`check` solo dice **qué** encontró («GPS», «modelo de cámara»), nunca escribe las coordenadas ni los valores.

## Lo que no hace

- **No borra lo que se ve en la imagen.** Placas de carros, números de casa, letreros, caras, pantallas con datos o el GPS que la cámara dibuja encima del video (OSD) siguen ahí. Revisa la imagen antes de subirla.
- **No quita datos que la cámara mete dentro del video comprimido** en sí (algunos modelos lo hacen). En los DJI que probamos no encontramos ninguno.
- No limpia RAW (`.DNG`, `.CR2` y similares).

## Pruebas

```
python -m unittest discover -s tests
```

Las pruebas crean sus propias fotos y videos con GPS inventado. Las de video se saltan si no hay ffmpeg.

## Licencia

MIT. © 2026 Ramón Ramírez Calderón (RamDron). Ver [LICENSE](LICENSE).

---

# English

## What it is for

Every phone photo and every drone video stores data you cannot see: the exact **GPS position**, the **date and time**, the camera **make, model and serial number**, the editing software and, in DJI videos, **telemetry tracks** with flight data. Some social networks strip it on upload and others do not; if you share the original file as a document, on a drive or in a group chat, all of it travels along.

This tool makes **clean copies** and checks that nothing is left:

- **JPEG:** removes the metadata blocks and copies the image data byte for byte. **No quality loss.** Keeps the photo's rotation and color profile.
- **PNG:** removes text, date and EXIF chunks. The image does not change.
- **HEIC, WEBP and TIFF:** saved as a new JPEG at quality 95.
- **Videos (MP4, MOV, MKV and others):** copies video and audio without re-encoding and drops metadata, chapters, cover images and data tracks (GPS and telemetry from DJI, GoPro and phones).
- **Neutral names:** `photo_01.jpg`, `video_01.mp4`. Original names such as `DJI_20260102030405_0001.MP4` or `PXL_20260102_….jpg` contain the date.
- **File date:** the date shown by Windows or macOS is changed too, so it is not the day you shot.
- **Side files:** warns you when a video has a `.SRT` next to it (DJI stores the GPS of every frame there), `.LRF` or `.THM`, so you do not upload them.
- **Never touches your originals.** Everything happens on your computer; nothing is uploaded anywhere.

## How to use it

### A. On Windows, nothing to install (drag and drop)

1. Download `metadata-cleaner.exe` from [Releases](../../releases/latest).
2. Select your photos or videos and drop them on the `.exe`.
3. A `no_metadata` folder with the clean copies appears next to your files (`sin_metadatos` if Windows is in Spanish).

**Videos** also need [ffmpeg](https://ffmpeg.org/download.html) installed (on Windows: `winget install Gyan.FFmpeg`). Photos do not.

The program is not signed (signing needs a paid certificate). If Windows shows "Windows protected your PC", click "More info" and then "Run anyway". If you would rather not, use option B and read the code: it is a single file.

### B. With Python (Windows, macOS or Linux)

```
pip install pillow
python metadata_cleaner.py check  folder_or_files       # what hidden data each file carries
python metadata_cleaner.py clean  folder_or_files       # clean copies in "no_metadata"
python metadata_cleaner.py clean  photos -o ready       # choose the output folder
python metadata_cleaner.py verify ready                 # checks that nothing is left
```

Options: `--keep-names` keeps the original names; `--lang es` or `--lang en` sets the message language. For iPhone HEIC photos: `pip install pillow-heif`.

`check` only says **what** it found ("GPS", "camera model"); it never prints coordinates or values.

## What it does not do

- **It does not remove what you can see in the picture.** License plates, house numbers, signs, faces, screens with data, or the GPS that the camera draws over the video (OSD) are still there. Look at the image before posting it.
- **It does not remove data a camera writes inside the compressed video itself** (some models do). We found none in the DJI files we tested.
- It does not clean RAW files (`.DNG`, `.CR2` and similar).

## Tests

```
python -m unittest discover -s tests
```

The tests create their own photos and videos with made-up GPS. Video tests are skipped when ffmpeg is not installed.

## License

MIT. © 2026 Ramón Ramírez Calderón (RamDron). See [LICENSE](LICENSE).
