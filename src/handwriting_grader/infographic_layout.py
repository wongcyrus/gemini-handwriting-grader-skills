"""Local illustrative teaching diagrams; no model calls."""

import io
import math

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps


NODE_COUNTS = {"process": 3, "combine": 3, "comparison": 2, "pathway": 2, "hub": 4}
ICON_NAMES = {"book", "tools", "team", "campus", "cap", "briefcase", "industry",
              "link", "lightbulb", "search", "checklist"}
COLORS = ("#2563eb", "#d97706", "#059669", "#7c3aed")
TINTS = ("#dbeafe", "#fef3c7", "#d1fae5", "#ede9fe")


def validate_png(data):
    if not isinstance(data, bytes) or not data.startswith(b"\x89PNG\r\n\x1a\n") or len(data) > 20 * 1024 * 1024:
        raise ValueError("Infographic must be a PNG of at most 20 MiB")
    with Image.open(io.BytesIO(data)) as image:
        if (image.format != "PNG" or getattr(image, "n_frames", 1) != 1
                or not 1 <= image.width <= 8192 or not 1 <= image.height <= 8192
                or image.width * image.height > 20_000_000):
            raise ValueError("Invalid infographic PNG dimensions or animation")
        image.verify()
    return data


def text_lines(text, *, size=44, width=1184, max_lines=2):
    font = ImageFont.load_default(size=size)
    lines, current = [], ""
    for word in text.split():
        if font.getlength(word) > width:
            raise ValueError("Infographic content is too dense; rewrite it instead of shrinking text")
        candidate = f"{current} {word}".strip()
        if current and font.getlength(candidate) > width:
            lines.append(current)
            current = word
        else:
            current = candidate
    if current:
        lines.append(current)
    if not lines or len(lines) > max_lines:
        raise ValueError("Infographic content is too dense; use short readable labels")
    return lines


def validate_visual(visual):
    if not isinstance(visual, dict) or visual.get("kind") not in NODE_COUNTS:
        raise ValueError("Infographics require a process, combine, comparison, pathway or hub visual")
    kind = visual["kind"]
    nodes = visual.get("nodes")
    if not isinstance(nodes, list) or len(nodes) != NODE_COUNTS[kind]:
        raise ValueError(f"{kind} infographic has the wrong number of visual nodes")
    for index, node in enumerate(nodes):
        if not isinstance(node, dict) or node.get("icon") not in ICON_NAMES:
            raise ValueError("Every infographic node requires a supported illustrative icon")
        width, size = (560, 50) if kind == "comparison" else (400, 44)
        if kind == "pathway":
            width = 510
        if kind == "hub" and index:
            width = 320
        if node.get("detail") and (kind == "pathway" or (kind == "hub" and index)):
            raise ValueError("Pathway and hub outcome nodes use short labels; keep descriptions in notes")
        for field, limit, font_size, lines in (
                ("label", 55, size, 2), ("detail", 55, 32, 2), ("tag", 18, 42, 1)):
            text = node.get(field, "")
            if not isinstance(text, str) or len(text) > limit or (field == "label" and not text.strip()):
                raise ValueError("Visual nodes need short labels, not descriptions")
            if text:
                text_lines(text, size=font_size, width=width, max_lines=lines)
    tip = visual.get("tip")
    if not isinstance(tip, str) or not tip.strip() or len(tip) > 100:
        raise ValueError("A visual infographic needs one short teaching takeaway")
    text_lines(tip, size=32, width=1248, max_lines=1)
    if kind == "pathway":
        relation = visual.get("relation")
        if not isinstance(relation, str) or not relation.strip() or len(relation) > 32:
            raise ValueError("A pathway needs a source-supported progression condition")
        text_lines(relation, size=34, width=480, max_lines=1)


def _icon(name, color, size=180):
    image = Image.new("RGBA", (180, 180))
    d = ImageDraw.Draw(image)
    if name == "book":
        d.polygon(((20, 38), (88, 28), (88, 145), (20, 155)), fill="white", outline=color, width=7)
        d.polygon(((92, 28), (160, 38), (160, 155), (92, 145)), fill="white", outline=color, width=7)
        for y in (60, 86, 112):
            d.line((34, y, 73, y - 5), fill=color, width=5)
            d.line((107, y - 5, 146, y), fill=color, width=5)
    elif name == "tools":
        d.rounded_rectangle((72, 49, 102, 157), radius=8, fill=color)
        d.polygon(((22, 30), (126, 30), (153, 48), (153, 68), (22, 68)), fill=color)
        d.line((30, 38, 115, 38), fill="white", width=5)
    elif name == "team":
        for x, y, radius in ((40, 77, 20), (90, 49, 26), (140, 77, 20)):
            d.ellipse((x - radius, y - radius, x + radius, y + radius), fill=color)
        d.rounded_rectangle((16, 107, 64, 156), radius=12, fill=color)
        d.rounded_rectangle((116, 107, 164, 156), radius=12, fill=color)
        d.rounded_rectangle((56, 85, 124, 158), radius=18, fill=color)
    elif name == "campus":
        d.polygon(((16, 54), (90, 16), (164, 54)), fill=color)
        for x in (30, 65, 100, 135):
            d.rectangle((x, 64, x + 15, 142), fill=color)
        d.rectangle((18, 151, 164, 164), fill=color)
    elif name == "cap":
        d.polygon(((48, 67), (132, 67), (132, 117), (90, 134), (48, 117)), fill=color)
        d.polygon(((12, 56), (90, 24), (168, 56), (90, 88)), fill=color, outline="white", width=5)
        d.line((162, 60, 162, 139), fill=color, width=7)
        d.ellipse((152, 130, 172, 152), fill=color)
    elif name == "briefcase":
        d.rounded_rectangle((60, 26, 120, 68), radius=9, outline=color, width=8)
        d.rounded_rectangle((20, 59, 160, 151), radius=14, fill=color)
        d.line((23, 98, 157, 98), fill="white", width=5)
        d.rounded_rectangle((79, 90, 101, 112), radius=4, fill="white")
    elif name == "industry":
        d.polygon(((20, 72), (64, 48), (64, 72), (109, 48), (109, 72),
                   (160, 48), (160, 156), (20, 156)), fill=color)
        d.rectangle((28, 20, 46, 72), fill=color)
        for x in (40, 80, 120):
            d.rectangle((x, 104, x + 20, 129), fill="white")
    elif name == "link":
        d.rounded_rectangle((17, 60, 107, 127), radius=31, outline=color, width=12)
        d.rounded_rectangle((73, 60, 163, 127), radius=31, outline=color, width=12)
    elif name == "lightbulb":
        d.ellipse((43, 23, 137, 117), fill=color)
        d.rectangle((67, 105, 113, 142), fill=color)
        d.line((69, 152, 111, 152), fill=color, width=8)
        for coordinates in ((14, 68, 29, 68), (151, 68, 166, 68), (34, 22, 22, 10),
                            (146, 22, 158, 10), (90, 4, 90, 15)):
            d.line(coordinates, fill=color, width=6)
        d.arc((61, 39, 115, 95), 190, 270, fill="white", width=6)
    elif name == "search":
        d.ellipse((21, 17, 126, 122), outline=color, width=12)
        d.line((111, 111, 158, 158), fill=color, width=19)
    elif name == "checklist":
        d.rounded_rectangle((28, 16, 151, 164), radius=10, fill="white", outline=color, width=7)
        for y in (54, 94, 134):
            d.line(((43, y), (51, y + 8), (66, y - 9)), fill=color, width=7)
            d.line((83, y, 131, y), fill=color, width=6)
    return image.resize((size, size), Image.Resampling.LANCZOS)


def _text(draw, text, x, y, *, width=400, size=44):
    for index, line in enumerate(text_lines(text, size=size, width=width)):
        draw.text((x, y + index * (size + 8)), line, fill="#172554", font_size=size, anchor="ma")


def _arrow(draw, start, end, color="#64748b"):
    draw.line((start, end), fill=color, width=9)
    angle = math.atan2(end[1] - start[1], end[0] - start[0])
    points = [end]
    for offset in (-0.55, 0.55):
        points.append((end[0] - 27 * math.cos(angle + offset), end[1] - 27 * math.sin(angle + offset)))
    draw.polygon(points, fill=color)


def _node(image, draw, node, center, index, *, radius=108, label_y=None, width=400, label_size=44):
    x, y = center
    draw.ellipse((x - radius, y - radius, x + radius, y + radius), fill=TINTS[index % 4])
    icon = _icon(node["icon"], COLORS[index % 4], round(radius * 1.6))
    image.alpha_composite(icon, (round(x - icon.width / 2), round(y - icon.height / 2)))
    if node.get("tag"):
        _text(draw, node["tag"], x, y - radius - 60, size=42, width=width)
    label_y = label_y if label_y is not None else y + radius + 40
    _text(draw, node["label"], x, label_y, size=label_size, width=width)
    if node.get("detail"):
        _text(draw, node["detail"], x, label_y + 120, size=32, width=width)


def render_teaching_infographic(content, original):
    visual = content["visual"]
    validate_visual(visual)
    with Image.open(io.BytesIO(original)) as source:
        background = ImageOps.fit(source.convert("RGB"), (1440, 810))
    background = background.filter(ImageFilter.GaussianBlur(48))
    image = Image.blend(background, Image.new("RGB", background.size, "#f8fafc"), 0.94).convert("RGBA")
    draw = ImageDraw.Draw(image)
    draw.text((80, 30), content["section_label"], fill="#475569", font_size=26)
    for index, line in enumerate(text_lines(content["heading"], size=50, width=1280)):
        draw.text((80, 78 + index * 58), line, fill="#172554", font_size=50)
    nodes, kind = visual["nodes"], visual["kind"]
    if kind in ("process", "combine"):
        if kind == "combine":
            draw.text((490, 290), "+", fill=COLORS[3], font_size=110, anchor="ma")
        else:
            _arrow(draw, (390, 355), (590, 355))
        _arrow(draw, (850, 355), (1050, 355))
        for index, (node, x) in enumerate(zip(nodes, (260, 720, 1180))):
            _node(image, draw, node, (x, 355), index, label_y=515)
    elif kind == "comparison":
        draw.line((720, 215, 720, 660), fill="#cbd5e1", width=5)
        draw.rounded_rectangle((657, 355, 783, 452), radius=30, fill="white")
        draw.text((720, 367), "VS", fill="#475569", font_size=58, anchor="ma")
        for index, (node, x) in enumerate(zip(nodes, (380, 1060))):
            _node(image, draw, node, (x, 370), index, label_y=525, width=560, label_size=50)
    elif kind == "pathway":
        draw.line(((455, 445), (730, 445), (730, 315)), fill=COLORS[3], width=10)
        _arrow(draw, (730, 315), (980, 315), COLORS[3])
        draw.rounded_rectangle((495, 385, 985, 440), radius=18, fill="white", outline="#ddd6fe", width=3)
        draw.text((740, 394), visual["relation"], fill=COLORS[3], font_size=34, anchor="ma")
        _node(image, draw, nodes[0], (345, 445), 0, label_y=590, width=510)
        _node(image, draw, nodes[1], (1100, 315), 2, label_y=460, width=510)
    else:
        draw.line(((380, 420), (720, 420)), fill="#64748b", width=9)
        draw.line(((720, 270), (720, 630)), fill="#64748b", width=9)
        _node(image, draw, nodes[0], (270, 420), 0, label_y=565, width=430)
        for index, (node, y) in enumerate(zip(nodes[1:], (270, 450, 630)), 1):
            _arrow(draw, (720, y), (912, y), COLORS[index])
            draw.ellipse((920, y - 60, 1040, y + 60), fill=TINTS[index])
            icon = _icon(node["icon"], COLORS[index], 100)
            image.alpha_composite(icon, (930, y - 50))
            if node.get("tag"):
                _text(draw, node["tag"], 1240, y - 62, width=320, size=26)
            _text(draw, node["label"], 1240, y - 15, width=320)
    draw.rounded_rectangle((48, 720, 1392, 776), radius=18, fill="white")
    draw.text((720, 729), visual["tip"], fill="#172554", font_size=32, anchor="ma")
    draw.text((80, 780), "Local visual teaching draft - teacher review required.", fill="#475569", font_size=20)
    return image.convert("RGB")
