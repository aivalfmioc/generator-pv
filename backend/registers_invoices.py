"""Invoice registers (FEN, BUGET, BENEFICIARI): database columns and Excel export."""
from io import BytesIO

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

REGISTERS = ("FEN", "BUGET", "BENEFICIARI")

COLUMNS = [
    # (header, width, number format)
    ("Nr. crt", 8, "0"),
    ("Data inregistrarii", 17, "DD.MM.YYYY"),
    ("Nr. factura", 22, "@"),
    ("Data emiterii", 14, "DD.MM.YYYY"),
    ("Data scadentei", 14, "DD.MM.YYYY"),
    ("Furnizor", 32, "@"),
    ("Cantitate", 11, "#,##0.##"),
    ("Valoare fara TVA", 17, "#,##0.00"),
    ("TVA", 14, "#,##0.00"),
    ("Total", 17, "#,##0.00"),
]


def ensure_schema(connection):
    """Add the register columns to an existing database (safe to run every start)."""
    connection.execute(
        """
        ALTER TABLE invoices
            ADD COLUMN IF NOT EXISTS register text
                CHECK (register IN ('FEN', 'BUGET', 'BENEFICIARI')),
            ADD COLUMN IF NOT EXISTS registered_at date
        """
    )


def set_register(connection, invoice_id, register):
    """Put an invoice in a register, or take it out with register=None. Returns False if not found."""
    row = connection.execute(
        """
        UPDATE invoices
        SET register = %s,
            registered_at = CASE
                WHEN %s::text IS NULL THEN NULL
                WHEN register IS DISTINCT FROM %s THEN CURRENT_DATE
                ELSE registered_at
            END
        WHERE invoice_id = %s
        RETURNING invoice_id
        """,
        (register, register, register, invoice_id),
    ).fetchone()
    return row is not None


def build_register_xlsx(connection, register):
    """Return the .xlsx bytes listing every invoice in one register."""
    rows = connection.execute(
        """
        SELECT i.invoice_number, i.invoice_date, i.due_date, s.name AS seller,
               i.registered_at, i.tax_rate,
               COALESCE(SUM(it.quantity), 0) AS quantity,
               COALESCE(SUM(it.quantity * it.unit_price), 0) AS net
        FROM invoices AS i
        LEFT JOIN companies AS s ON s.company_id = i.seller_id
        LEFT JOIN invoice_items AS it ON it.invoice_id = i.invoice_id
        WHERE i.register = %s
        GROUP BY i.invoice_id, s.name
        ORDER BY i.registered_at, i.invoice_id
        """,
        (register,),
    ).fetchall()
    # Create the Excel workbook and sheet, set up headers and formatting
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

    for number, row in enumerate(rows, start=1):
        net = row["net"]
        vat = (net * row["tax_rate"] / 100).quantize(net.__class__("0.01"))
        values = [
            number,  row["registered_at"], row["invoice_number"], row["invoice_date"], row["due_date"],
            row["seller"], row["quantity"], net, vat, net + vat,
        ]
        for col, value in enumerate(values, start=1):
            cell = sheet.cell(row=number + 1, column=col, value=value)
            cell.number_format = COLUMNS[col - 1][2]

    if rows:
        total_row = len(rows) + 2
        sheet.cell(row=total_row, column=5, value="TOTAL").font = Font(bold=True)
        for col in (7, 8, 9):
            letter = get_column_letter(col)
            cell = sheet.cell(row=total_row, column=col, value=f"=SUM({letter}2:{letter}{total_row - 1})")
            cell.font = Font(bold=True)
            cell.number_format = COLUMNS[col - 1][2]

    buffer = BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()
