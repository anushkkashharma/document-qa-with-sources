"""Generate our own test PDFs (fictional organisation, no PII).

    python scripts/make_samples.py

samples/            the sample documents provided with the brief (not generated)
samples/own/        our own extra test set; its Markdown files are hand-written,
                    its PDFs are generated here
samples/updated/    a changed version of the provided remote-work policy, used to
                    demonstrate clean replacement on re-upload (generated here)
"""
from __future__ import annotations

import sys
from pathlib import Path

from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "samples" / "own"
PROVIDED_UPDATED = ROOT / "samples" / "updated"

PASSWORD = ("Password and MFA Policy", "Version 3.1 - Effective 1 March 2026 - Owner: IT Security", [
    ("1. Purpose", [
        "This policy sets the minimum standard for passwords and multi-factor authentication (MFA) on all "
        "company systems. It applies to employees, contractors and service accounts.",
    ]),
    ("2. Password Requirements", [
        "Passwords must be at least 14 characters long. Passphrases made of four or more random words are "
        "encouraged.",
        "Passwords must not contain the company name, the user's own name or a dictionary word on its own.",
        "Passwords do not expire on a schedule. They must be changed immediately if there is any sign that "
        "they have been exposed.",
        "The last 12 passwords cannot be reused.",
    ]),
    ("3. Password Managers", [
        "Staff must store work passwords in the approved company password manager. Saving work passwords in "
        "web browsers, spreadsheets or notes is not allowed.",
        "Shared accounts must use a shared vault in the password manager, never a password sent by chat or email.",
    ]),
    ("4. Multi-Factor Authentication", [
        "MFA is mandatory for email, VPN, the HR system, cloud consoles and any system that holds customer data.",
        "The preferred second factor is an authenticator app or a hardware security key. SMS codes are only "
        "allowed when neither of these is available, and require approval from IT Security.",
        "Lost or replaced phones must be reported to the IT Service Desk within 24 hours so that MFA can be "
        "re-enrolled.",
    ]),
    ("5. Account Lockout", [
        "Accounts are locked for 15 minutes after 10 failed sign-in attempts. Repeated lockouts are reviewed "
        "by IT Security.",
    ]),
    ("6. Exceptions", [
        "Exceptions to this policy must be approved in writing by the Head of IT Security and are reviewed "
        "every six months.",
    ]),
])

REMOTE_V1 = ("Remote Work and VPN Policy", "Version 2.0 - Effective 1 July 2025 - Owner: People & Culture", [
    ("1. Eligibility", [
        "Employees who have completed their probation period may work remotely with their manager's agreement.",
        "Employees can work remotely for up to three days per week. Teams may agree on shared office days.",
    ]),
    ("2. Working Location", [
        "Remote work must be done from a private location within the country of employment. Working from "
        "another country requires prior approval from People & Culture, for no more than 20 working days in a "
        "calendar year.",
        "Confidential calls must not be taken in public places such as cafes, trains or airports.",
    ]),
    ("3. VPN Use", [
        "The company VPN must be connected whenever company systems are accessed from outside the office.",
        "The VPN must not be used on personal devices. Only company-managed laptops may connect.",
        "Public Wi-Fi may only be used when the VPN is connected. Hotspots from a personal phone are preferred.",
    ]),
    ("4. Equipment and Expenses", [
        "The company provides a laptop, a monitor and a headset for remote work. Employees may claim up to "
        "$300 once every two years for a desk chair or desk, with receipts.",
        "Home internet costs are not reimbursed.",
    ]),
    ("5. Health and Safety", [
        "Employees must complete the home workstation self-assessment within two weeks of starting remote work "
        "and report any injury that happens while working at home to their manager on the same day.",
    ]),
])

# The "changed version" used to demonstrate clean replacement on re-upload.
REMOTE_V2 = ("Remote Work and VPN Policy", "Version 2.1 - Effective 1 January 2027 - Owner: People & Culture", [
    ("1. Eligibility", [
        "Employees who have completed their probation period may work remotely with their manager's agreement.",
        "Employees can work remotely for up to two days per week. Teams must agree on at least three shared "
        "office days.",
    ]),
    *REMOTE_V1[2][1:3],
    ("4. Equipment and Expenses", [
        "The company provides a laptop, a monitor and a headset for remote work. Employees may claim up to "
        "$400 once every two years for a desk chair or desk, with receipts.",
        "Home internet costs are not reimbursed.",
    ]),
    REMOTE_V1[2][4],
])

RETENTION = ("Data Retention Policy", "Version 1.4 - Effective 1 February 2026 - Owner: Legal & Compliance", [
    ("1. Purpose and Scope", [
        "This policy explains how long company records are kept and how they are disposed of. It covers "
        "records in every format, including email, documents, databases and backups.",
    ]),
    ("2. Retention Periods", [
        "Financial records, including invoices and tax records, are kept for seven years after the end of the "
        "financial year.",
        "Employee records are kept for seven years after the employee leaves.",
        "Customer contracts are kept for seven years after the contract ends.",
        "Email is kept for three years and then deleted automatically, unless it is subject to a legal hold.",
        "System and security logs are kept for 12 months.",
        "Job applications from unsuccessful candidates are deleted after 6 months.",
    ]),
    ("3. Backups", [
        "Daily backups are kept for 35 days. Monthly backups are kept for 13 months. Backups are encrypted and "
        "stored in a second region.",
    ]),
    ("4. Legal Hold", [
        "When Legal & Compliance issues a legal hold, the affected records must not be deleted or changed "
        "until the hold is released in writing, even if their retention period has ended.",
    ]),
    ("5. Disposal", [
        "Paper records must be shredded using the locked confidential waste bins. Electronic records must be "
        "deleted from the system and from any local copies.",
        "Laptops and storage devices are wiped by IT using a certified erasure tool before reuse or disposal.",
    ]),
    ("6. Responsibilities", [
        "Each record owner is responsible for applying the retention periods to their records. Legal & "
        "Compliance reviews this policy every year.",
    ]),
])


# Changed version of the provided remote-work policy (Northwind Analytics is the
# fictional company used in the brief's samples). Changes: remote days 3 -> 2,
# lost-device reporting 2 hours -> 1 hour.
PROVIDED_REMOTE_V31 = ("Remote Work and VPN Policy", "Northwind Analytics Pty Ltd | Version 3.1 | Owner: IT Governance", [
    ("1. Eligibility", [
        "1.1 Employees may work remotely up to 2 days per week with line manager approval.",
        "1.2 Contractors may work remotely only where their contract allows it.",
    ]),
    ("2. Equipment and network", [
        "2.1 Remote work must be done on a company-managed laptop. Personal computers must not be used to access "
        "internal systems.",
        "2.2 The corporate VPN must be used whenever connecting from a public or shared Wi-Fi network.",
    ]),
    ("3. Lost or stolen devices", [
        "3.1 A lost or stolen company device must be reported to the service desk within 1 hour of discovery.",
        "3.2 The service desk will remotely lock and, if necessary, wipe the device.",
    ]),
    ("4. Working overseas", [
        "4.1 Working from outside the country requires written approval from IT Governance at least 10 business "
        "days before travel.",
        "4.2 Approval is not granted for countries on the restricted-travel list maintained by Security.",
    ]),
])


def build_pdf(path: Path, spec, footer: str = "Example Co. - Internal policy") -> None:
    title, subtitle, sections = spec
    styles = getSampleStyleSheet()
    body = ParagraphStyle("body", parent=styles["BodyText"], fontSize=10.5, leading=14, spaceAfter=6)

    def on_page(canvas, doc):
        canvas.saveState()
        canvas.setFont("Helvetica", 8)
        canvas.drawString(20 * mm, 12 * mm, footer)
        canvas.drawRightString(190 * mm, 12 * mm, f"Page {doc.page}")
        canvas.restoreState()

    story = [Paragraph(title, styles["Title"]), Paragraph(subtitle, styles["Italic"]), Spacer(1, 8)]
    for heading, paras in sections:
        story.append(Paragraph(heading, styles["Heading2"]))
        for p in paras:
            story.append(Paragraph(p, body))
    doc = SimpleDocTemplate(str(path), pagesize=A4, title=title, author="Example Co.",
                            topMargin=20 * mm, bottomMargin=22 * mm)
    doc.build(story, onFirstPage=on_page, onLaterPages=on_page)


def main() -> None:
    OUT.mkdir(exist_ok=True)
    (OUT / "updated").mkdir(exist_ok=True)
    build_pdf(OUT / "password-and-mfa-policy.pdf", PASSWORD)
    build_pdf(OUT / "remote-work-and-vpn-policy.pdf", REMOTE_V1)
    build_pdf(OUT / "data-retention-policy.pdf", RETENTION)
    build_pdf(OUT / "updated" / "remote-work-and-vpn-policy.pdf", REMOTE_V2)
    PROVIDED_UPDATED.mkdir(exist_ok=True)
    build_pdf(PROVIDED_UPDATED / "remote-work-and-vpn-policy.pdf", PROVIDED_REMOTE_V31,
              footer="Northwind Analytics - Internal")
    print("Wrote sample PDFs to", OUT, file=sys.stderr)


if __name__ == "__main__":
    main()
