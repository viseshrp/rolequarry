"""Concise, linked PDF briefs. Full text and original fields accompany the PDFs."""

from io import BytesIO

from research_recovery import public_url


def render(rows, volume):
    from reportlab.pdfgen.canvas import Canvas
    from reportlab.lib.utils import simpleSplit
    from reportlab.lib.colors import HexColor

    stream = BytesIO()
    pdf = Canvas(stream, pagesize=(612, 792), pageCompression=1, invariant=1)
    pdf.setTitle(f"RoleQuarry · Research {volume}")
    ink = HexColor("#153247")
    accent = HexColor("#05685F")
    muted = HexColor("#425766")

    def draw(x, y, text, size=10, bold=False, color=ink, width=510, maxlines=1):
        font = "Helvetica-Bold" if bold else "Helvetica"
        pdf.setFillColor(color)
        pdf.setFont(font, size)
        clean = " ".join(str(text or "").split()).encode("cp1252", "replace").decode("cp1252")
        lines = simpleSplit(clean, font, size, width)
        for n, s in enumerate(lines[:maxlines]):
            if (
                n + 1 == maxlines
                and len(lines) > maxlines
                or pdf.stringWidth(s, font, size) > width
            ):
                while s and pdf.stringWidth(s + "...", font, size) > width:
                    s = s[:-1]
                s = s.rstrip() + "..."
            pdf.drawString(x, y, s)
            y -= size + 4
        return y

    for number, r in enumerate(rows, 1):
        pdf.setFillColor(ink)
        pdf.rect(0, 724, 612, 68, stroke=0, fill=1)
        draw(
            46,
            750,
            "ROLEQUARRY    /    RESEARCH     " + str(volume).zfill(2),
            12,
            True,
            HexColor("#ffffff"),
        )
        draw(456, 750, "Record " + str(r["id"]), 10, False, HexColor("#ffffff"), 114)
        y = draw(46, 686, r["title"], 21, True, maxlines=2)
        y = draw(
            46,
            y - 8,
            (r["employer"] or "Employer unknown")
            + "   /   "
            + (r["location"] or "Location unknown"),
            12,
            True,
            accent,
            maxlines=2,
        )
        draw(
            46,
            y - 7,
            f"{r['profile']}   /   {r['family']}   /   {r['kind']}   /   {r['source']}",
            10,
            False,
            muted,
        )
        draw(
            46,
            y - 25,
            f"Posted {r['posted'] or 'unknown'}     Observed {r['observed'] or 'unknown'}     Closes {r['closes'] or 'unknown'}",
            10,
            False,
            muted,
        )
        y -= 62
        for key, label in [
            ("review", "Saved assessment"),
            ("highlight", "Resume emphasis from review"),
            ("cautions", "Reviewer cautions"),
            ("missing", "Missing from source"),
            ("responsibility", "Responsibilities"),
            ("qualification", "Qualification excerpt"),
            ("preference", "Preferred"),
            ("alternative", "Alternatives"),
            ("skills", "Skill mentions"),
            ("experience", "Experience mentions"),
            ("check", "Check before applying"),
        ]:
            if not r[key] or y < 166:
                continue
            draw(46, y, label, 10, True, accent)
            y = draw(46, y - 15, r[key], 10, maxlines=min(3, int((y - 115) / 14))) - 12
        if public_url(r["url"]):
            pdf.setFillColor(accent)
            pdf.roundRect(46, 68, 162, 30, 5, stroke=0, fill=1)
            draw(59, 79, "Open original posting", 11, True, HexColor("#ffffff"))
            pdf.linkURL(r["url"], (46, 68, 208, 98), relative=0, thickness=0)
        draw(
            46,
            37,
            "Full record in results.jsonl. Confirm availability and location.",
            9,
            False,
            muted,
        )
        draw(489, 37, f"{number} / {len(rows)}", 9, False, muted, 74)
        pdf.showPage()
    pdf.save()
    return stream.getvalue()


def links(data):
    from pypdf import PdfReader

    doc = PdfReader(BytesIO(data), strict=True)
    result = []
    for page in doc.pages:
        page_links = []
        for ref in page.get("/Annots", []):
            action = ref.get_object().get("/A", {})
            if action.get("/S") != "/URI":
                raise ValueError("Unexpected PDF action")
            page_links.append(str(action["/URI"]))
        if len(page_links) > 1:
            raise ValueError("Unexpected PDF links")
        result.append(page_links[0] if page_links else "")
    return result


def volumes_for(rows, out, max_bytes):
    """Bisect an oversized part and audit the exact URI on every output page."""
    n = 0

    def save(batch):
        nonlocal n
        data = render(batch, n + 1)
        if len(data) > max_bytes:
            if len(batch) == 1:
                raise ValueError("PDF budget cannot fit a single record")
            mid = len(batch) // 2
            save(batch[:mid])
            save(batch[mid:])
            return
        expected = [r["url"] if public_url(r["url"]) else "" for r in batch]
        if links(data) != expected:
            raise ValueError("PDF link verification failed")
        n += 1
        (out / f"brief-{n:05}.pdf").write_bytes(data)

    for start in range(0, len(rows), 250):
        save(rows[start : start + 250])
    return n
