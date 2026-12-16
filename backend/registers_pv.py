"""PV registers (PVFEN, PVBUGET, PVBENEFICIARI): database columns and Excel export.

A PV (proces verbal) belongs to one invoice, so its register is stored on the
invoices row, next to the invoice's own register.
"""
from io import BytesIO

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from register_entries import set_entry

REGISTERSPV = ("PVFEN", "PVBUGET", "PVBENEFICIARI")

COLUMNS = [
    # (header, width, number format)
    ("Nr. crt", 8, "0"),
    ("Furnizor", 32, "@"),
    ("Data inregistrarii", 17, "DD.MM.YYYY"),
    ("Nr. factura", 22, "@"),
    ("Data emiterii", 14, "DD.MM.YYYY"),
    ("Total", 17, "#,##0.00"),
]
TOTAL_COLUMN = 6


def ensure_schema(connection):
    """Add the PV register columns to an existing database (safe to run every start)."""
    connection.execute(
        """
        ALTER TABLE invoices
            ADD COLUMN IF NOT EXISTS pv_register text
                CHECK (pv_register IN ('PVFEN', 'PVBUGET', 'PVBENEFICIARI')),
            ADD COLUMN IF NOT EXISTS pv_registered_at date
        """
    )


def set_pv_register(connection, invoice_id, register):
    """Put an invoice's PV in a register, or take it out with register=None. Returns False if not found."""
    return set_entry(connection, "pv", invoice_id, register)


def build_pv_register_xlsx(connection, register):
    """Return the .xlsx bytes listing every PV in one register."""
    rows = connection.execute(
        """
        SELECT e.number, e.invoice_id, e.registered_at,
               i.invoice_number, i.invoice_date, s.name AS seller, i.tax_rate,
               COALESCE(SUM(it.quantity * it.unit_price), 0) AS net
        FROM register_entries AS e
        LEFT JOIN invoices AS i ON i.invoice_id = e.invoice_id
        LEFT JOIN companies AS s ON s.company_id = i.seller_id
        LEFT JOIN invoice_items AS it ON it.invoice_id = i.invoice_id
        WHERE e.register = %s
        GROUP BY e.register, e.number, i.invoice_id, s.name
        ORDER BY e.number
        """,
        (register,),
    ).fetchall()

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = register
    header_fill = PatternFill("solid", fgColor="1F3A5F")

    for col, (title, width, _) in enumerate(COLUMNS, start=1):
        cell = sheet.cell(row=1, column=col, value=title)
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = header_fill
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        sheet.column_dimensions[get_column_letter(col)].width = width
    sheet.freeze_panes = "A2"

    for line, row in enumerate(rows, start=2):
        number = row["number"]
        if row["invoice_id"] is None:
            # Unregistered: keep the number, leave the rest of the row blank
            sheet.cell(row=line, column=1, value=number).number_format = COLUMNS[0][2]
            continue
        net = row["net"]
        vat = (net * row["tax_rate"] / 100).quantize(net.__class__("0.01"))
        # Same order as COLUMNS
        values = [
            number, row["seller"], row["registered_at"], row["invoice_number"],
            row["invoice_date"], net + vat,
        ]
        for col, value in enumerate(values, start=1):
            cell = sheet.cell(row=line, column=col, value=value)
            cell.number_format = COLUMNS[col - 1][2]

    if rows:
        total_row = len(rows) + 2
        sheet.cell(row=total_row, column=TOTAL_COLUMN - 1, value="TOTAL").font = Font(bold=True)
        letter = get_column_letter(TOTAL_COLUMN)
        cell = sheet.cell(row=total_row, column=TOTAL_COLUMN, value=f"=SUM({letter}2:{letter}{total_row - 1})")
        cell.font = Font(bold=True)
        cell.number_format = COLUMNS[TOTAL_COLUMN - 1][2]

    buffer = BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()
