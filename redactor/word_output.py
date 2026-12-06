"""Construct a minimal Word package from sanitized text, tables and RGB images."""
from io import BytesIO
from xml.etree import ElementTree as ET
from zipfile import ZIP_DEFLATED, ZipFile

from .output import publish

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
A = "http://schemas.openxmlformats.org/drawingml/2006/main"
WP = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
PIC = "http://schemas.openxmlformats.org/drawingml/2006/picture"
PR = "http://schemas.openxmlformats.org/package/2006/relationships"
CT = "http://schemas.openxmlformats.org/package/2006/content-types"
XML = "http://www.w3.org/XML/1998/namespace"

for prefix, namespace in (("w", W), ("r", R), ("a", A), ("wp", WP), ("pic", PIC)):
    ET.register_namespace(prefix, namespace)


def tag(name, ns=W):
    return f"{{{ns}}}{name}"


def el(parent, local, ns=W, **attrs):
    return ET.SubElement(parent, tag(local, ns), attrs)


def attr(name, value):
    return {tag(name): str(value)}


class WordPackage:
    def __init__(self, stream, page_points=(595, 842), margin=50):
        self.zip = ZipFile(stream, "w", ZIP_DEFLATED)
        self.document = ET.Element(tag("document"))
        self.body = el(self.document, "body")
        self.page_points = page_points
        self.margin = margin
        self.parts = {"document": self.document}
        self.rels = {"document": []}
        self.image_count = 0

    def relationship(self, part, kind, target):
        relationships = self.rels[part]
        rid = f"rId{len(relationships) + 1}"
        relationships.append((rid, kind, target))
        return rid

    def story(self, kind):
        name = f"{kind}1"
        self.parts[name] = ET.Element(tag({"header": "hdr", "footer": "ftr"}[kind]))
        self.rels[name] = []
        self.relationship("document", kind, name + ".xml")
        return name, self.parts[name]

    @staticmethod
    def paragraph(parent, value="", bold=False):
        paragraph = el(parent, "p")
        run = el(paragraph, "r")
        if bold:
            el(el(run, "rPr"), "b")
        for index, line in enumerate(value.split("\n")):
            if index:
                el(run, "br")
            el(run, "t", **{tag("space", XML): "preserve"}).text = line
        return paragraph

    def picture(self, parent, part, image, width_pt, height_pt):
        self.image_count += 1
        number = self.image_count
        path = f"media/image{number}.png"
        with BytesIO() as data:
            # Fresh surface intentionally carries no source metadata.
            clean = image.copy()
            clean.info.clear()
            with clean:
                clean.save(data, format="PNG")
            self.zip.writestr("word/" + path, data.getvalue())
        rid = self.relationship(part, "image", path)
        paragraph = el(parent, "p")
        properties = el(paragraph, "pPr")
        el(properties, "spacing", **{tag("after"): "0", tag("before"): "0"})
        inline = el(el(el(paragraph, "r"), "drawing"), "inline", WP)
        cx, cy = str(max(1, round(width_pt * 12700))), str(max(1, round(height_pt * 12700)))
        el(inline, "extent", WP, cx=cx, cy=cy)
        el(inline, "docPr", WP, id=str(number), name=f"Изображение {number}")
        graphic = el(el(inline, "graphic", A), "graphicData", A, uri=PIC)
        picture = el(graphic, "pic", PIC)
        nv = el(picture, "nvPicPr", PIC)
        el(nv, "cNvPr", PIC, id="0", name=f"Image {number}")
        el(nv, "cNvPicPr", PIC)
        fill = el(picture, "blipFill", PIC)
        el(fill, "blip", A, **{tag("embed", R): rid})
        el(el(fill, "stretch", A), "fillRect", A)
        shape = el(picture, "spPr", PIC)
        transform = el(shape, "xfrm", A)
        el(transform, "off", A, x="0", y="0")
        el(transform, "ext", A, cx=cx, cy=cy)
        el(el(shape, "prstGeom", A, prst="rect"), "avLst", A)
        return paragraph

    @staticmethod
    def table(parent, columns):
        table = el(parent, "tbl")
        props = el(table, "tblPr")
        el(props, "tblW", **{tag("w"): "5000", tag("type"): "pct"})
        borders = el(props, "tblBorders")
        for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
            el(borders, edge, **{tag("val"): "single", tag("sz"): "4", tag("color"): "888888"})
        grid = el(table, "tblGrid")
        for _ in range(columns):
            el(grid, "gridCol", **attr("w", max(1, 9600 // columns)))
        return table

    @staticmethod
    def relations(items):
        root = ET.Element("Relationships", xmlns=PR)
        for rid, kind, target in items:
            ET.SubElement(root, "Relationship", Id=rid, Type=f"{R}/{kind}", Target=target)
        return root

    def write_xml(self, path, element):
        self.zip.writestr(path, ET.tostring(element, encoding="utf-8", xml_declaration=True))

    def finish(self):
        section = el(self.body, "sectPr")
        for rid, kind, _ in self.rels["document"]:
            if kind in ("header", "footer"):
                el(section, kind + "Reference", **{tag("type"): "default", tag("id", R): rid})
        width, height = (str(round(pt * 20)) for pt in self.page_points)
        el(section, "pgSz", **{tag("w"): width, tag("h"): height})
        margins = {tag(side): str(round(self.margin * 20)) for side in ("top", "bottom", "left", "right")}
        el(section, "pgMar", **margins, **{tag("header"): "340", tag("footer"): "340", tag("gutter"): "0"})
        types = ET.Element("Types", xmlns=CT)
        ET.SubElement(types, "Default", Extension="rels", ContentType="application/vnd.openxmlformats-package.relationships+xml")
        ET.SubElement(types, "Default", Extension="png", ContentType="image/png")
        for part, element in self.parts.items():
            kind = {"header1": "header", "footer1": "footer"}.get(part, "document")
            content_type = "application/vnd.openxmlformats-officedocument.wordprocessingml."
            content_type += "document.main+xml" if kind == "document" else f"{kind}+xml"
            ET.SubElement(types, "Override", PartName=f"/word/{part}.xml", ContentType=content_type)
            self.write_xml(f"word/{part}.xml", element)
            if self.rels[part]:
                self.write_xml(f"word/_rels/{part}.xml.rels", self.relations(self.rels[part]))
        self.write_xml("[Content_Types].xml", types)
        self.write_xml("_rels/.rels", self.relations([("rId1", "officeDocument", "word/document.xml")]))


def raster_word(document, target, boxes_by_page, progress):
    if len(boxes_by_page) != document.pages:
        raise ValueError("Page count mismatch")
    with publish(target, document.path) as stream:
        package = WordPackage(stream, margin=18)
        try:
            for index, boxes in enumerate(boxes_by_page):
                progress(index + 1, document.pages)
                image, (width, height) = document.raster(index, boxes)
                with image:
                    scale = min(555 / width, 788 / height)
                    paragraph = package.picture(package.body, "document", image, width * scale, height * scale)
                    props = paragraph.find(tag("pPr"))
                    el(props, "jc", **attr("val", "center"))
                    if index:
                        props.insert(0, ET.Element(tag("pageBreakBefore")))
            package.finish()
        finally:
            package.zip.close()
