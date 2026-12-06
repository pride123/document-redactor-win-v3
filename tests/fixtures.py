import os
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont
from pypdf import PdfReader, PdfWriter
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

ARIAL = Path(os.environ["WINDIR"]) / "Fonts" / "arial.ttf"
DEMO_LINES = (
    "ВЫМЫШЛЕННЫЙ ДОКУМЕНТ",
    "ИНН: 9900000017",
    "СНИЛС: 999-000-000 14",
    "Телефон: +7 (000) 555-01-42",
    "Почта: demo@example.invalid",
    "Контрольная строка остаётся",
)
HIDDEN = "SYNTHETIC_HIDDEN_LAYER_57391"
ATTACHMENT = b"SYNTHETIC_ATTACHMENT_PAYLOAD_01617"
META = "SYNTHETIC_AUTHOR_MARKER_41408"
VISIBLE_PRIVATE = "PRIVATE DEMO"
OCR_PRIVATE = "scan@example.invalid"


def generate(folder):
    folder.mkdir(parents=True, exist_ok=True)
    pdfmetrics.registerFont(TTFont("DemoArial", ARIAL))
    path = folder / "text.pdf"
    draw = canvas.Canvas(str(path), pagesize=(500, 600), invariant=1)
    draw.setFont("DemoArial", 23)
    for index, line in enumerate(DEMO_LINES):
        draw.drawString(44, 535 - index * 46, line)
    draw.showPage()
    draw.setFont("DemoArial", 23)
    draw.drawString(44, 535, "Вторая страница")
    draw.save()

    # Offset CropBox and existing /Rotate exercise both page-to-device transforms.
    writer = PdfWriter()
    writer.add_page(PdfReader(path).pages[0])
    page = writer.pages[0]
    page.cropbox.lower_left = (10, 18)
    page.cropbox.upper_right = (480, 580)
    page.rotate(90)
    writer.write(folder / "rotated.pdf")

    bitmap = Image.new("RGB", (1460, 1060), "#fffcf8")
    pencil = ImageDraw.Draw(bitmap)
    font = ImageFont.truetype(ARIAL, 61)
    for index, line in enumerate(("ВЫМЫШЛЕННЫЙ СКАН", "СНИЛС: 999-000-000 14", "Почта: " + OCR_PRIVATE,
                                   "Бумажная копия документа", "Контрольная строка остаётся")):
        pencil.text((120, 100 + 155 * index), line, font=font, fill="#152025")
    bitmap.save(folder / "scan.png")
    exif = bitmap.getexif()
    exif[274] = 6
    bitmap.transpose(Image.Transpose.ROTATE_90).save(folder / "scan.jpg", quality=92, exif=exif)
    scan = canvas.Canvas(str(folder / "scan.pdf"), pagesize=(500, 360), invariant=1)
    scan.drawImage(ImageReader(bitmap), 10, 10, 480, 340)
    scan.save()
    mix = canvas.Canvas(str(folder / "hybrid.pdf"), pagesize=(500, 400), invariant=1)
    mix.setFont("DemoArial", 16)
    mix.drawString(28, 370, "Текстовый ИНН: 9900000017")
    mix.drawImage(ImageReader(bitmap), 10, 12, 480, 336)
    mix.save()

    buffer = BytesIO()
    draw = canvas.Canvas(buffer, pagesize=(500, 360), invariant=1)
    draw.setTitle(META)
    draw.setFont("Helvetica", 27)
    draw.drawString(55, 270, VISIBLE_PRIVATE)
    draw.drawString(55, 72, "Visible control")
    hidden = draw.beginText(50, 185)
    hidden.setTextRenderMode(3)
    hidden.textLine(HIDDEN)
    draw.drawText(hidden)
    draw.acroForm.textfield(name="synthetic-field", value="SYNTHETIC_FORM_VALUE",
                            x=55, y=109, width=220, height=25)
    draw.linkURL("https://example.invalid/", (45, 45, 300, 87))
    draw.save()
    buffer.seek(0)
    writer = PdfWriter(clone_from=buffer)
    writer.add_metadata({"/Author": META})
    writer.add_attachment("fictional.txt", ATTACHMENT)
    writer.write(folder / "hidden.pdf")
    path = folder / "hidden.pdf"
    update = PdfWriter(path, incremental=True)
    update.add_metadata({"/Author": META + "_REVISION"})
    revised = BytesIO()
    update.write(revised)
    path.write_bytes(revised.getvalue())


if __name__ == "__main__":
    import sys

    generate(Path(sys.argv[1]))
