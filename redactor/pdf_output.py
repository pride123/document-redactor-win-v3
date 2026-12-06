"""Write a fresh PDF containing one lossless RGB image on each page."""
import zlib


class ImagePdf:
    def __init__(self, stream, page_count):
        self.stream = stream
        self.offsets = [0]
        self.write(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
        self.object(b"<< /Type /Catalog /Pages 2 0 R >>")
        kids = " ".join(f"{3 + i * 3} 0 R" for i in range(page_count))
        self.object(f"<< /Type /Pages /Count {page_count} /Kids [{kids}] >>".encode("ascii"))

    def write(self, data):
        self.stream.write(data)

    def start_object(self):
        self.offsets.append(self.stream.tell())
        self.write(f"{len(self.offsets) - 1} 0 obj\n".encode("ascii"))

    def object(self, body):
        self.start_object()
        self.write(body + b"\nendobj\n")

    def stream_object(self, dictionary, payload):
        self.start_object()
        self.write(f"<< {dictionary} /Length {len(payload)} >>\nstream\n".encode("ascii"))
        self.write(payload)
        self.write(b"\nendstream\nendobj\n")

    def add_page(self, image, points):
        page_id = len(self.offsets)
        width_pt, height_pt = (f"{value:.6f}" for value in points)
        self.object((
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {width_pt} {height_pt}] "
            f"/Resources << /XObject << /Im {page_id + 2} 0 R >> >> "
            f"/Contents {page_id + 1} 0 R >>"
        ).encode("ascii"))
        self.stream_object("", f"q {width_pt} 0 0 {height_pt} 0 0 cm /Im Do Q\n".encode("ascii"))
        self.stream_object(
            f"/Type /XObject /Subtype /Image /Width {image.width} /Height {image.height} "
            "/ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /FlateDecode",
            zlib.compress(image.tobytes(), level=6),
        )

    def finish(self):
        xref = self.stream.tell()
        self.write(f"xref\n0 {len(self.offsets)}\n0000000000 65535 f \n".encode("ascii"))
        for offset in self.offsets[1:]:
            if offset > 9999999999:
                raise ValueError("PDF too large for its cross-reference table")
            self.write(f"{offset:010d} 00000 n \n".encode("ascii"))
        self.write((
            f"trailer\n<< /Size {len(self.offsets)} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n"
        ).encode("ascii"))
