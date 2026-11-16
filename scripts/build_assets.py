"""Draw explanatory portfolio graphics; not screenshots of a fabricated GUI."""

from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs/images"
NAVY = "#0b1020"
WHITE = "#edf2ff"
MUTED = "#acb8d0"
TEAL = "#75decf"
PURPLE = "#b2a1ff"
LINE = "#303c5c"


def font(size, bold=False):
    candidates = [
        Path("C:/Windows/Fonts") / ("segoeuib.ttf" if bold else "segoeui.ttf"),
        Path("/usr/share/fonts/truetype/dejavu")
        / ("DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf"),
    ]
    for path in candidates:
        if path.exists():
            return ImageFont.truetype(str(path), size)
    raise RuntimeError("Install a Cyrillic-capable font: Segoe UI or DejaVu Sans")


def base(w, h):
    image = Image.new("RGB", (w, h), NAVY)
    d = ImageDraw.Draw(image)
    for y in range(h):
        k = y / h
        d.line((0, y, w, y), fill=(11 + int(k * 4), 16 + int(k * 7), 32 + int(k * 12)))
    for x in range(0, w, 80):
        d.line((x, 0, x, h), fill="#141d33")
    for y in range(0, h, 80):
        d.line((0, y, w, y), fill="#141d33")
    return image, d


def arrow(d, start, end, color=TEAL):
    x, y = start
    xx, yy = end
    d.line((x, y, xx, yy), fill=color, width=4)
    d.polygon([(xx, yy), (xx - 14, yy - 8), (xx - 14, yy + 8)], fill=color)


def cover(square):
    w, h = (1400, 1400) if square else (1600, 900)
    im, d = base(w, h)
    m = 86
    d.rounded_rectangle((m, 70, m + 395, 120), radius=25, fill="#1c2942", outline=LINE)
    d.text((m + 22, 79), "AI / WORKFLOW AUTOMATION", font=font(22, True), fill=TEAL)
    y = 230 if square else 180
    title = (
        "ИИ-агент\nобработки контента"
        if square
        else "Контент — в работу.\nРезультат — в систему."
    )
    d.multiline_text(
        (m, y), title, font=font(88 if square else 78, True), fill=WHITE, spacing=2
    )
    d.text(
        (m, y + 245 if square else y + 205),
        "AI Content Automation Agent",
        font=font(34),
        fill=PURPLE,
    )
    cy = 690 if square else 510
    cw = (w - 2 * m - 44) / 3
    for i, (label, heading, body) in enumerate(
        [
            ("01 / INPUT", "Получить", "JSONL · Telegram\nПроверка и dedup"),
            (
                "02 / PROCESS",
                "Обработать",
                "LLM · строгий JSON\nSQLite · до 3 запросов",
            ),
            ("03 / OUTPUT", "Передать", "Карточка · отчёт\nКонтроль ошибок"),
        ]
    ):
        x = m + i * (cw + 22)
        d.rounded_rectangle(
            (x, cy, x + cw, cy + 225 if square else cy + 185),
            radius=20,
            fill="#172139",
            outline=LINE,
            width=2,
        )
        d.text((x + 24, cy + 24), label, font=font(19, True), fill=TEAL)
        d.text(
            (x + 24, cy + 66),
            heading,
            font=font(35 if square else 38, True),
            fill=WHITE,
        )
        d.multiline_text((x + 24, cy + 122), body, font=font(22), fill=MUTED, spacing=7)
    fy = 1110 if square else 765
    d.line((m, fy, w - m, fy), fill=LINE, width=2)
    d.text(
        (m, fy + 34),
        "Python · asyncio · SQLite · API",
        font=font(29 if square else 25),
        fill=WHITE,
    )
    d.text(
        (m, fy + 92 if square else fy + 78),
        "Пример работы — синтетические данные",
        font=font(22 if square else 20),
        fill=MUTED,
    )
    return im


def architecture():
    im, d = base(1600, 1080)
    d.text(
        (80, 72),
        "СБОР · ОБРАБОТКА · СОХРАНЕНИЕ · ДОСТАВКА",
        font=font(22, True),
        fill=TEAL,
    )
    d.text(
        (80, 130),
        "От входящей записи до сохранённого результата",
        font=font(48, True),
        fill=WHITE,
    )
    d.text(
        (80, 215),
        "Очередь, контроль состояния и проверка ответа модели",
        font=font(29),
        fill=MUTED,
    )
    nodes = [
        ("Вход", "JSONL / Telethon", "формат · source + ID"),
        ("Очередь SQLite", "pending → processing", "atomic claim · WAL"),
        ("LLM + validator", "requests / JSON", "до 3 HTTP · retry 0"),
        ("Результат", "analysis / error", "отчёт / owner bot"),
    ]
    for i, (title, mid, sub) in enumerate(nodes):
        x = 70 + i * 387
        w = 300
        d.rounded_rectangle(
            (x, 350, x + w, 565), radius=20, fill="#172139", outline=LINE, width=2
        )
        d.text((x + 22, 380), title, font=font(29, True), fill=WHITE)
        d.text((x + 22, 447), mid, font=font(22), fill=TEAL)
        d.text((x + 22, 499), sub, font=font(20), fill=MUTED)
        if i < 3:
            arrow(d, (x + w + 12, 455), (x + 375, 455))
    for x, title, body in [
        (
            80,
            "Не тратить лишнее",
            "Identity dedup · clone анализа темы\nPending >24 ч → outdated без AI",
        ),
        (
            825,
            "Не терять состояние",
            "Persistent pause · heartbeat\nОшибки сохраняются отдельно",
        ),
    ]:
        d.rounded_rectangle(
            (x, 680, x + 695, 875), radius=20, fill="#141d33", outline=LINE
        )
        d.text((x + 28, 707), title, font=font(32, True), fill=PURPLE)
        d.multiline_text((x + 28, 772), body, font=font(25), fill=MUTED, spacing=12)
    d.text(
        (80, 971),
        "Один worker process · параллельный network I/O · последовательные SQLite writes",
        font=font(26),
        fill=WHITE,
    )
    return im


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    for name, image in [
        ("cover.png", cover(True)),
        ("cover-wide.png", cover(False)),
        ("architecture.png", architecture()),
    ]:
        image.save(OUT / name, optimize=True)
    print("Explanatory images generated without EXIF or user metadata.")


if __name__ == "__main__":
    main()
