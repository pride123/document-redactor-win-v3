from pathlib import Path

from PIL import Image, ImageDraw


icon = Image.new("RGBA", (256, 256))
draw = ImageDraw.Draw(icon)
draw.rounded_rectangle((14, 14, 241, 241), radius=52, fill="#00665c")
draw.rounded_rectangle((70, 42, 187, 211), radius=13, fill="white")
for y in (78, 123, 168):
    draw.rounded_rectangle((89, y, 168, y + 10), radius=4, fill="#8bb4ac")
draw.rounded_rectangle((62, 111, 195, 146), radius=7, fill="#162a35")
icon.save(Path(__file__).resolve().parents[1] / "assets" / "app.ico")
