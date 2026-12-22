# -*- coding: utf-8 -*-
"""
Convertit un lot de fichiers images (HEIC, WEBP, AVIF, PNG, TIFF, PDF, RAW…) en
JPEG ou PNG (PNG conserve la transparence).

Utilise ImageMagick via ``wand`` pour les formats bitmap et PyMuPDF (``fitz``)
pour les PDF (une image par page à 300 DPI, à la largeur demandée). Les fichiers originaux sont déplacés
dans un sous-dossier portant leur extension d'origine.

Variables d'environnement :
  FOLDER_PATH     — dossier source (défaut : répertoire du script).
  CONVERT_FORMAT  — format cible : "jpg" ou "png" (défaut : "jpg").
  PDF_WIDTH_MM    — largeur d'impression des PDF en mm (défaut : la leur).
  PDF_SIDE        — côté mesuré : "largeur" (défaut) ou "court".
  SELECTED_FILES  — liste de noms séparés par ``|`` (filtre optionnel).

Dépendances : Wand (ImageMagick), PyMuPDF (fitz)
"""


#############################################################
#                          IMPORTS                          #
#############################################################
import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import CONSTANTS

CONSTANTS.ensure_imagemagick_env()

from wand.image import Image
import pymupdf as fitz  # PyMuPDF ; "fitz" est un alias déprécié

#############################################################
#                           PATH                            #
#############################################################
folder_path = Path(os.environ.get("FOLDER_PATH", str(Path(__file__).resolve().parent)))

#############################################################
#                         CONTENT                           #
#############################################################
# Format cible : "jpg" (défaut, aplati sur fond) ou "png" (transparence
# conservée). ``wand`` gère les deux via ``Image.format``.
TARGET_FORMAT = os.environ.get("CONVERT_FORMAT", "jpg").strip().lower()
if TARGET_FORMAT not in ("jpg", "png"):
    TARGET_FORMAT = "jpg"
WAND_FORMAT = "jpeg" if TARGET_FORMAT == "jpg" else "png"

# Largeur voulue de la 1re page d'un PDF (0 = taille du fichier) ; les
# autres pages suivent la même échelle.
PDF_WIDTH_MM = float(os.environ.get("PDF_WIDTH_MM") or 0)
DPI = 300

# Récupérer les fichiers sélectionnés depuis Hub (si applicable)
selected_files_string = os.environ.get("SELECTED_FILES", "")
selected_files_set = set(selected_files_string.split("|")) if selected_files_string else None

# La liste de base exclut déjà ".jpg" (seul ".jpeg" y figure, pour
# normaliser cette variante) ; on retire aussi le format cible lui-même
# quand il vaut png, pour ne pas reconvertir des PNG déjà en PNG.
convertible_extensions = (".avif", ".heic", ".webp", ".png", ".tiff", ".jpeg", ".bmp", ".gif", ".psd", ".svg", ".ico", ".jfif", ".jpe", ".jif", ".jfi", ".pdf")
RAW_EXTENSIONS = (".dng", ".cr2", ".cr3", ".nef", ".arw", ".raf", ".orf",
                  ".rw2", ".pef", ".srw")
convertible_extensions += RAW_EXTENSIONS
if TARGET_FORMAT == "png":
    convertible_extensions = tuple(ext for ext in convertible_extensions if ext != ".png")
all_files = [file for file in sorted(folder_path.iterdir()) if file.is_file() and file.suffix.lower() in convertible_extensions]
files_to_process = [file for file in all_files if file.name in selected_files_set] if selected_files_set else all_files
total_files_count = len(files_to_process)


def create_folder(folder_name):
    """Crée le sous-dossier ``folder_name`` dans folder_path s'il n'existe pas encore."""
    new_folder_path = folder_path / folder_name
    new_folder_path.mkdir(exist_ok=True)

#############################################################
#                           MAIN                            #
#############################################################
print(f"Conversion en {TARGET_FORMAT.upper()}")
print(f"Dossier de travail: {folder_path}")
print(f"Fichiers trouvés: {total_files_count}")

if total_files_count == 0:
    print("Aucun fichier à convertir trouvé.")
else:
    for index, file in enumerate(files_to_process):
        file_name = file.stem
        file_extension = file.suffix.lower()
        print(f"Image {index + 1}/{total_files_count}")
        create_folder(f"{file_extension[1:]}")

        try:
            if file_extension == ".pdf":
                pdf_document = fitz.open(str(file))
                page_count = len(pdf_document)
                # Texte et vectoriel rendus directement à la taille finale :
                # nets à toute largeur, mise en page jamais recomposée.
                zoom = DPI / 72
                if PDF_WIDTH_MM:
                    rect = pdf_document[0].rect
                    side = (min(rect.width, rect.height)
                            if os.environ.get("PDF_SIDE") == "court"
                            else rect.width)
                    zoom *= PDF_WIDTH_MM / 25.4 * 72 / side
                # Police absente du PDF : remplacée au rendu, donc à vérifier.
                missing = sorted({
                    font[3] for page in pdf_document
                    for font in page.get_fonts(full=True)
                    if font[1] == "n/a" and font[2] != "Type3"})
                if missing:
                    print("  [!] Polices non incluses dans "
                          f"{file.name}, à vérifier : {', '.join(missing)}",
                          file=sys.stderr)  # toast rouge dans Hub
                # Images agrandies lissées (sinon gros pixels carrés),
                # masque de transparence compris.
                for xref in {x for page in pdf_document
                             for img in page.get_images(full=True)
                             for x in img[:2] if x}:
                    pdf_document.xref_set_key(xref, "Interpolate", "true")
                for page_index, page in enumerate(pdf_document):
                    print(f"  - Conversion de la page {page_index + 1}/{page_count}")
                    pixmap_image = page.get_pixmap(
                        matrix=fitz.Matrix(zoom, zoom))
                    pixmap_image.set_dpi(DPI, DPI)
                    out_path = folder_path / f"{file_name}_{page_index + 1:03}.{TARGET_FORMAT}"
                    pixmap_image.save(str(out_path))
                pdf_document.close()
            elif file_extension in RAW_EXTENSIONS:
                # RAW développé avec rawpy (balance des blancs boîtier).
                import rawpy
                from PIL import Image as PILImage
                with rawpy.imread(str(file)) as raw:
                    rgb = raw.postprocess(use_camera_wb=True, output_bps=8)
                out_path = folder_path / f"{file_name}.{TARGET_FORMAT}"
                if TARGET_FORMAT == "jpg":
                    PILImage.fromarray(rgb).save(out_path, "JPEG",
                                                 quality=95)
                else:
                    PILImage.fromarray(rgb).save(out_path, "PNG")
            else:
                with Image(filename=str(file)) as actual_file:
                    actual_file.format = WAND_FORMAT
                    out_path = folder_path / f"{file_name}.{TARGET_FORMAT}"
                    actual_file.save(filename=str(out_path))

            dest_folder = folder_path / f"{file_extension[1:]}"
            file.rename(dest_folder / file.name)
        except Exception as exception:
            print(f"  [X] Erreur pour {file.name}: {exception}")

print("Terminé")
