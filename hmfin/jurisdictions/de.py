"""Germany: the base categories, the tax tags the Einkommensteuererklärung sorts by, and what the
model is told about German documents.

The tax tags name the return's broad buckets, not its lines: which Anlage and which line is the
return preparation of hmfin#1, and a tag chosen now must still mean the same thing then.
"""
NAME = "Germany"

CATEGORIES = [
    ("income", "Income", None),
    ("income.salary", "Salary", "income"),
    ("income.capital", "Interest and dividends", "income"),
    ("income.other", "Other income", "income"),
    ("housing", "Housing", None),
    ("housing.rent", "Rent", "housing"),
    ("housing.mortgage", "Mortgage", "housing"),
    ("housing.utilities", "Energy and water", "housing"),
    ("housing.services", "Household services and trades", "housing"),
    ("insurance", "Insurance", None),
    ("insurance.health", "Health and care insurance", "insurance"),
    ("insurance.liability", "Liability and household insurance", "insurance"),
    ("insurance.life", "Life and pension insurance", "insurance"),
    ("insurance.vehicle", "Vehicle insurance", "insurance"),
    ("living", "Daily living", None),
    ("living.groceries", "Groceries", "living"),
    ("living.health", "Doctors and pharmacy", "living"),
    ("living.children", "Children and childcare", "living"),
    ("living.clothing", "Clothing", "living"),
    ("transport", "Transport", None),
    ("subscriptions", "Subscriptions and telecom", None),
    ("work", "Work expenses", None),
    ("education", "Education", None),
    ("donations", "Donations", None),
    ("taxes", "Taxes and fees", None),
    ("savings", "Savings and investments", None),
    ("transfers", "Transfers between own accounts", None),
    ("other", "Other", None),
]

# The budget works on a few groups, not on categories (docs/architecture.md, "Reading and acceptance"): a wrong guess
# on one row hardly moves a month. Every category maps to exactly one group, so a month adds up.
# A category with no entry here, a household's own for instance, counts as "other".
GROUPS = [
    ("housing", "Housing"),
    ("mortgage", "Mortgage"),
    ("living", "Daily living"),
    ("children", "Children"),
    ("mobility", "Mobility"),
    ("insurance", "Insurance"),
    ("health", "Health"),
    ("leisure", "Leisure and subscriptions"),
    ("savings", "Savings and investments"),
    ("taxes", "Taxes and fees"),
    ("work", "Work"),
    ("income", "Income"),
    ("other", "Everything else"),
]

GROUP = {
    "income": "income", "income.salary": "income", "income.capital": "income", "income.other": "income",
    "housing": "housing", "housing.rent": "housing", "housing.mortgage": "mortgage",
    "housing.utilities": "housing", "housing.services": "housing",
    "insurance": "insurance", "insurance.health": "insurance", "insurance.liability": "insurance",
    "insurance.life": "insurance", "insurance.vehicle": "insurance",
    "living": "living", "living.groceries": "living", "living.clothing": "living",
    "living.health": "health", "living.children": "children",
    "transport": "mobility",
    "subscriptions": "leisure",
    "work": "work", "taxes": "taxes",
    "education": "other", "donations": "other",
    "savings": "savings",
    "transfers": "other", "other": "other",
}

TAX_TAGS = [
    ("de:werbungskosten", "Work-related expenses (Werbungskosten)",
     "Costs of earning a salary: work equipment, commuting, training, a home office."),
    ("de:sonderausgaben", "Special expenses (Sonderausgaben)",
     "Pension and health insurance contributions, church tax, donations, school fees."),
    ("de:haushaltsnah", "Household services (haushaltsnahe Dienstleistungen, Handwerker)",
     "Labour part of cleaning, gardening, repairs and trades in the home, paid by transfer."),
    ("de:aussergewoehnlich", "Extraordinary burdens (außergewöhnliche Belastungen)",
     "Medical costs not reimbursed, care costs, disability-related costs."),
    ("de:kapitalertraege", "Capital income (Kapitalerträge)",
     "Interest, dividends, sale gains and the withheld tax on them."),
    ("de:kinder", "Children (Kinderbetreuung, Kindergeld)",
     "Childcare costs and child benefit."),
    ("de:vermietung", "Letting (Vermietung und Verpachtung)",
     "Rent received and the costs of a let property."),
]

PROMPT = (
    "The documents are German. Dates are day-first (31.01.2026); amounts use a comma for "
    "decimals and a dot for thousands (1.234,56 €). On a Kontoauszug, Soll or a minus is money "
    "out, Haben or no sign is money in; Buchungstag is the booking date, Wertstellung (Valuta) the "
    "value date. Verwendungszweck is the purpose text; End-to-End-Referenz, Mandatsreferenz or "
    "Kundenreferenz is the reference. An invoice (Rechnung) shows a due date as 'zahlbar bis' or "
    "'fällig am'. A contract shows its notice period as 'Kündigungsfrist'. On a Kontoauszug the booking date is never a "
    "Sunday: of two dates in a row the bank's column headings say which is which. The opening "
    "balance is the Anfangssaldo or alter Kontostand, the closing balance the Endsaldo or neuer "
    "Kontostand; a credit balance is positive, an overdraft (Soll) negative. A bank books on working days: of two "
    "dates on a line, one on a weekend or a holiday is the value date."
)

# What a booking is by the words a shop, a bank or an office prints everywhere in the country, for rows read by
# code (store.categorise). Asked only when neither a rule nor an earlier booking of the same payee says so.
# The first match wins. Public names only.
WORDS = [
    ("income.salary", r"lohn/gehalt|\bgehalt\b|\bbezüge\b"),
    ("living.children", r"kinderbetreuung|kindergarten|kindertages|\bkita\b|\bkiga\b|kinderkrippe|smyths toys"),
    ("income.other", r"familienkasse|elterngeld|\beltg\b|familie und soziales"),
    ("housing.mortgage", r"darlehen|sondertilgung|tilgung"),
    ("housing.rent", r"\bmiete\b|gesamtmiete|kaltmiete|warmmiete"),
    ("housing.utilities", r"n-ergie|stadtwerke|e\.on|vattenfall|abschlag (?:strom|gas)"),
    ("housing.services", r"hausgeld|hausverwaltung|jahresabr\."),
    ("insurance.vehicle", r"kfz-versicherung|autoversicherung"),
    ("insurance.health", r"krankenversicherung|krankenkasse|\bkranken\b|zahnzusatz"),
    ("insurance.life", r"lebensversicherung|rentenversicherung|riester|rürup"),
    ("insurance.liability", r"haftpflicht|hausrat|rechtsschutz"),
    ("insurance", r"versicherung"),
    ("subscriptions", r"vodafone|telekom|telefonica|\bo2\b|rundfunk|ard zdf|netflix|spotify|fitx|fitness|apple\.com|itunes|audible"),
    ("transport", r"\bvag\b|deutsche bahn|db vertrieb|\baral\b|\bshell\b|\besso\b|tankstelle|\bjet\b|parkhaus|leasing|sixt|\bmvg\b|\bbvg\b|dbvertrieb|logpay|lufthansa|ryanair|easyjet|\btaxi\b|\bt[uü]e?v\b"),
    ("living.groceries", r"\brewe\b|edeka|\bedk\b|\bdespar\b|naturkost|\baldi\b|\blidl\b|kaufland|\bpenny\b|\bnetto\b|\bnorma\b|ebl-natur|alnatura|bäckerei|der beck|\bflink\b"),
    ("living.health", r"apotheke|zahnarzt|kieferorthop|\bdr\. ?med|klinik|dermatolog|\bpraxis\b|synlab|aponeo"),
    ("living.clothing", r"breuninger|zalando|\bh&m\b|p\+c|peek|zara|wöhrl|woehrl|marc o|sportscheck|intimissimi|limango|bestsecret|best secret|veepee"),
    ("living", r"\bdm-drog|\bdm fil|galeria|tchibo|nespresso|dm drogerie|rossmann|\bmueller\b|\bmüller\b|amazon|amzn|ikea|galaxus|karstadt|saturn|media ?markt|mcdonald|restaurant|casinocard|booking\.com|airbnb|aliexpress|\bebay\b|thalia|\bflaconi|\bobi\b"),
    ("taxes", r"finanzamt|einkommensteuer|steuerverwaltung|kfz-steuer|einwohneramt|einwohnermeldeamt|generalkonsulat"),
    ("savings", r"consors|depot|sparplan|wertpapier"),
    ("transfers", r"own funds transfer|internal family transfer|american ?express|own account|eigenes konto|\b\d{16} [a-z]|kreditkartenabrechnung|umbuchung"),
    ("taxes", r"balance of settlement|saldo der abschluss|gebühr|abrechnung \d|kontoführung|monatliches entgelt|auslandseinsatz|^jahresbeitrag"),
    ("other", r"auszahlung|bargeld|geldautomat|\bga nr"),
]

# The return's sections (hmfin#1): what the Einkommensteuererklärung asks per form, fed by the tax
# tags above. A section's figure is a sum the person copies into ELSTER; hmfin submits nothing.
#
# - `tag`: the tax tag that puts a transaction or a document in the section;
# - `categories`: where untagged candidates are looked for, offered once a year in one list
#   (docs/architecture.md, "Reading and acceptance"), never counted until tagged;
# - `direction`: `out` sums money paid (a refund lowers it), `in` money received, `net` both;
#   `paid_only` counts only payments, so child benefit tagged `de:kinder` is not a refund of fees;
# - `rate` and `cap` (cents): a figure the law derives, such as the §35a credit;
# - `portfolio`: Anlage KAP also takes the portfolio's year (hmfin#2);
# - `note`: what hmfin cannot know and the person checks.
# Amounts as in the law for 2025 and later; a change in the law is a change here.
SECTIONS = [
    {"slug": "werbungskosten", "form": "Anlage N", "label": "Work-related expenses (Werbungskosten)",
     "tag": "de:werbungskosten", "categories": ["work", "education"], "direction": "out",
     "note": "Only the part above the employee allowance of 1,230 EUR lowers the tax."},
    {"slug": "sonderausgaben", "form": "Hauptvordruck, Anlage Vorsorgeaufwand, Anlage Sonderausgaben",
     "label": "Special expenses (Sonderausgaben)", "tag": "de:sonderausgaben",
     "categories": ["insurance.health", "insurance.life", "donations"], "direction": "out",
     "note": "Health and pension contributions withheld from a salary are on the payslip certificate, not here."},
    {"slug": "aussergewoehnlich", "form": "Anlage Außergewöhnliche Belastungen",
     "label": "Extraordinary burdens (außergewöhnliche Belastungen)", "tag": "de:aussergewoehnlich",
     "categories": ["living.health"], "direction": "out",
     "note": "Only the part above the reasonable burden, which depends on income and children, counts."},
    {"slug": "haushaltsnah", "form": "Anlage Haushaltsnahe Aufwendungen",
     "label": "Household services and trades (§35a EStG)", "tag": "de:haushaltsnah",
     "categories": ["housing.services"], "direction": "out", "rate": 20, "cap": 400_000,
     "note": "Labour, travel and machine costs only, paid by transfer. The credit is 20 %: at most "
             "4,000 EUR for household services, 1,200 EUR for trades; the form splits the two."},
    {"slug": "kinder", "form": "Anlage Kind", "label": "Childcare (Kinderbetreuungskosten)", "tag": "de:kinder",
     "categories": ["living.children"], "direction": "out", "paid_only": True, "rate": 80, "cap": 480_000,
     "note": "80 % of the cost counts, at most 4,800 EUR per child under 14; the cap here is for one child."},
    {"slug": "kapitalertraege", "form": "Anlage KAP", "label": "Capital income (Kapitalerträge)",
     "tag": "de:kapitalertraege", "categories": ["income.capital"], "direction": "in", "portfolio": True,
     "note": "The bank's tax certificate (Steuerbescheinigung) is the figure to enter; this is the cross-check."},
    {"slug": "vermietung", "form": "Anlage V", "label": "Letting (Vermietung und Verpachtung)",
     "tag": "de:vermietung", "categories": [], "direction": "net",
     "note": "Depreciation (AfA) of the property is not a payment and is added on the form."},
]
