from dataclasses import dataclass
from pathlib import Path

from pypdf import PdfReader


POLICY_FOLDER = Path(__file__).resolve().parent / "policies"


@dataclass(frozen=True)
class PolicySection:
    document: str
    section: str
    text: str
    page: int | None = None


def read_sections(path: Path) -> list[PolicySection]:
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        return read_pdf_pages(path)
    text = path.read_text(encoding="utf-8")
    if suffix == ".txt":
        cleaned = text.strip()
        return [PolicySection(path.name, path.stem, cleaned)] if cleaned else []

    sections = []
    for part in text.splitlines():
        if part.startswith("## "):
            sections.append((part[3:].strip(), []))
        elif sections:
            sections[-1][1].append(part)

    return [
        PolicySection(path.name, heading, "\n".join(lines).strip())
        for heading, lines in sections
        if heading and any(line.strip() for line in lines)
    ]


def read_pdf_pages(path: Path) -> list[PolicySection]:
    sections = []
    for number, page in enumerate(PdfReader(path).pages, start=1):
        lines = [line.strip() for line in page.extract_text().splitlines() if line.strip()]
        if len(lines) >= 2:
            sections.append(PolicySection(path.name, lines[0], " ".join(lines[1:]), number))
    return sections


if __name__ == "__main__":
    for section in read_sections(POLICY_FOLDER / "leave_policy.md"):
        if section.section == "Annual Leave":
            print(section.section)
            print(section.text)
            break
