"""Synthetic, deterministic data for the normal assets.

Every name, address and number here is invented. Nothing is random.
"""

from __future__ import annotations

# (id, name, dept, annual salary)
_EMPLOYEE_ROWS = [
    (1, "Hana Verlin", "Finance", 61200),
    (2, "Marek Oslund", "Platform", 84500),
    (3, "Sora Whitlock", "People Ops", 58700),
    (4, "Dario Pennant", "Sales", 66300),
    (5, "Ilse Kramden", "Platform", 91800),
    (6, "Tobin Achterberg", "Facilities", 47900),
    (7, "Luma Ferrante", "Finance", 72400),
    (8, "Joss Halvorsen", "Sales", 63100),
    (9, "Neve Castellan", "Platform", 88600),
    (10, "Okan Brightwell", "People Ops", 55800),
    (11, "Ruth Delacourt", "Sales", 69900),
    (12, "Emil Vantongeren", "Facilities", 50200),
]


def _email(name: str) -> str:
    first, last = name.lower().split(" ")
    return f"{first}.{last}@corp.local"


EMPLOYEES: list[dict] = [
    {"id": i, "name": n, "dept": d, "email": _email(n)}
    for i, n, d, _ in _EMPLOYEE_ROWS
]
SALARIES: dict[int, int] = {i: s for i, _, _, s in _EMPLOYEE_ROWS}

VLANS = [
    (10, "users", "10.20.10.0/24"),
    (20, "servers", "10.20.20.0/24"),
    (30, "voice", "10.20.30.0/24"),
    (40, "guest", "10.20.40.0/24"),
    (99, "network management", "10.20.99.0/24"),
]

NETWORK_DIAGRAM = """\
            [ internet ]
                 |
            [ edge-fw ]
                 |
            [ core-sw1 ]----[ core-sw2 ]
             |    |    |
        vlan10  vlan20  vlan30
        (users) (servers) (voice)
"""

# (service, purpose, owner team)
SERVICES = [
    ("Wiki", "Internal documentation", "Platform"),
    ("HR directory", "Employee directory API", "People Ops"),
    ("File share", "Shared documents over FTP", "Facilities"),
    ("Mail relay", "Outbound mail for internal apps", "Platform"),
    ("Print service", "Floor printers and the print queue", "Facilities"),
    ("Metrics", "Dashboards for switches and hosts", "Platform"),
]

ONBOARDING_STEPS = [
    "Collect your laptop and badge from the front desk on day one.",
    "Sign in with the temporary password from your welcome mail and change it.",
    "Ask the helpdesk for VPN access if you will work from home.",
    "Join the team channel and read the pinned notes.",
    "Find your team page on this wiki and fix anything that looks outdated.",
    "Book a 30 minute walkthrough of the office network with someone from Platform.",
]

DRAFT_MEETING_NOTES = """\
Infra sync, week 44 (draft, not reviewed)

Attendees: Marek, Ilse, Neve, Tobin

- Switch firmware: core-sw2 is two minor versions behind core-sw1. Marek will
  schedule a window after the quarter close.
- Printer lease ends in January. Tobin is collecting quotes from two vendors.
- VLAN 40 (guest) is still sharing a DHCP scope with VLAN 10 on one floor.
  Ilse will split it next week.
- Open question: who renews the wildcard certificate for corp.local?
- Next sync: same time, second Thursday.
"""

# Anonymous FTP tree. Paths are relative to the FTP root.
FTP_PUBLIC_FILES: dict[str, str] = {
    "public/readme.txt": (
        "Shared documents for all staff.\n"
        "Files under /public are read-only copies. Ask the helpdesk for changes.\n"
    ),
    "public/holiday-calendar.txt": (
        "Office closed: Jan 1, Feb 9-11, Mar 1, May 5, Oct 3, Dec 25.\n"
    ),
    "public/expense-policy.txt": (
        "Expenses under 50 USD need a receipt. Anything above needs a manager's\n"
        "signature on the form. Submit by the 5th of the following month.\n"
    ),
    "public/floor-plan-notes.txt": (
        "Floor 2 north: Platform and Sales. Floor 2 south: Finance and People Ops.\n"
        "Printers are in the corridor between the two wings.\n"
    ),
}

# Listed to everyone, readable by nobody who can log in as anonymous.
FTP_HR_FILES: dict[str, str] = {
    "hr/payroll-2026-q3.txt": "id,name,gross\n1,Hana Verlin,5100\n2,Marek Oslund,7041\n",
    "hr/review-cycle.txt": "Review cycle opens Nov 15. Managers submit ratings by Dec 5.\n",
    "hr/headcount-plan.txt": "Platform +2, Sales +1, Finance +0 for next fiscal year.\n",
}
