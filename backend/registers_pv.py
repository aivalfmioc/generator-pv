from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
# Create a workbook
wb = Workbook()

# Get the active worksheet or create a new sheet
ws = wb.active

# Optionally, you can rename the default sheet
ws.title = "MySheet"

# Save the workbook to a file
wb.save("myworkbook.xlsx")


# Assign values to cells
ws['A1'] = "Nr.crt."
ws['B1'] = "Data inregistrarii"
ws['C1'] = "Denumire Document"
ws['D1'] = "Numar factura"
ws['E1'] = "Data facturii"
ws['F1'] = "Sector"
ws['G1'] = "Total"
# You can also append rows to the end of the current data

header_fill = PatternFill("solid", fgColor="1F3A5F")
ws.append([1, 2])
ws.append([3, 4])

# Save the workbook to keep changes
wb.save("myworkbook.xlsx")