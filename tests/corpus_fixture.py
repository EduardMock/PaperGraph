"""A style corpus of invented papers. No published text: the corpus itself never enters the repository."""
from pathlib import Path

PAPERS = {
    "alder_2030": """# Introduction

The colour of garden ponds is known to change with the seasons. In recent years, many keepers have reported green water in spring, which is caused by algae. However, the role of shade remains unknown, because only few ponds were watched for a whole year.

In this work we aim to compare shaded and open ponds over one year. To this end, we visit twelve ponds every week and note the colour of the water, using a painted card as the scale.

# Methods

The ponds were visited every Monday at noon. All samples were taken with a glass jar, which was rinsed twice and filled below the surface. The colour was compared with a painted card, and the depth was measured with a wooden rod.

# Results and discussion

Figure 1 shows the colour of the water over the year. The open ponds are found to be greener in April than in March, reaching the darkest card in May. In contrast, the shaded ponds stay clear until June, as is shown in Fig. 2, and their colour is nearly constant.

Figure 1. A caption that is no paragraph and that has more than twenty-five words, so that only the word at its start can tell the reader and the program that it is one.

# Conclusions

In summary, we have shown that shade keeps ponds clear for two months longer. The colour of the open ponds follows the light, while the shaded ponds follow the temperature of the water. In the future, the same card could be used for lakes.

# Acknowledgements

We thank the keepers of the twelve ponds for their patience, for the many cups of tea on cold mornings, and for the glass jar that was lent to us for a whole year.
""",
    "birch_2031": """# Introduction

Bread is baked in every village of the valley, and the crust is known to depend on the oven. Although many recipes are given in old books, the time between kneading and baking has not been studied, because the books do not mention it.

# Methods

The dough was mixed from flour, water and salt in a wooden bowl. Each loaf was weighed before and after baking, using the scale of the village shop. The oven was heated with beech wood for two hours, and the temperature was read from a dial.

# Results and discussion

The loaves are seen to rise faster in warm rooms, as is shown in Fig. 3. Furthermore, the crust of the late loaves is darker than the crust of the early loaves, indicating that the dough keeps changing after the kneading. The weight is lower by a tenth after baking.

The measured crust is in good agreement with the simulated crust, which is shown in Fig. 4. Therefore, the simple model of the oven is considered to be sufficient, while the experiment is needed for the salt.
""",
    "erratum_birch_2031": "# Results\n\nThe weight in the third line of the second table is wrong and is replaced by the weight of the fourth line in the same table of the original work.\n",
}


def write_papers(folder: Path) -> Path:
    folder.mkdir(parents=True)
    for name, text in PAPERS.items():
        (folder / f"{name}.txt").write_text(text, encoding="utf-8")
    return folder


def pdf(path: Path, pages: list[list[tuple[float, float, float, str]]]) -> Path:
    """A PDF with text only: pages of (x, distance from the top, size, text)."""
    kids = " ".join(f"{4 + 2 * i} 0 R" for i in range(len(pages)))
    objects = ["<< /Type /Catalog /Pages 2 0 R >>", f"<< /Type /Pages /Kids [{kids}] /Count {len(pages)} >>",
               "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    for i, lines in enumerate(pages):
        body = "\n".join(f"BT /F1 {s} Tf {x} {792 - y} Td ({t}) Tj ET" for x, y, s, t in lines)
        objects += [f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 3 0 R >> >> /Contents {5 + 2 * i} 0 R >>",
                    f"<< /Length {len(body)} >>\nstream\n{body}\nendstream"]
    out, places = "%PDF-1.4\n", []
    for i, o in enumerate(objects, 1):
        places.append(len(out))
        out += f"{i} 0 obj\n{o}\nendobj\n"
    table = "".join(f"{p:010d} 00000 n \n" for p in places)
    path.write_text(f"{out}xref\n0 {len(objects) + 1}\n0000000000 65535 f \n{table}trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
                    f"startxref\n{len(out)}\n%%EOF\n", encoding="latin-1")
    return path
