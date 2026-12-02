import json
import logging
import os
from decimal import Decimal
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit
import psycopg
from psycopg.rows import dict_row
from invoice_xml import InvoiceXmlError, parse_invoice_xml


FRONTEND_DIR = Path(__file__).resolve().parent.parent / "frontend"
MAX_UPLOAD_BYTES = 5 * 1024 * 1024


def load_env_file(path):
    """Read KEY=VALUE lines from backend/.env into os.environ (real env vars win)."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip('"'))


load_env_file(Path(__file__).resolve().parent / ".env")


def connect():
    return psycopg.connect(
        host=os.getenv("PGHOST", "localhost"),
        port=int(os.getenv("PGPORT", "5432")),
        dbname=os.environ["PGDATABASE"],
        user=os.environ["PGUSER"],
        password=os.environ["PGPASSWORD"],
        row_factory=dict_row,
    )


def find_or_create_company(connection, company):
    """Reuse a company with the same VAT number (or, without one, the same name)."""
    if company["vat_number"]:
        row = connection.execute(
            "SELECT company_id FROM companies WHERE vat_number = %s ORDER BY company_id LIMIT 1",
            (company["vat_number"],),
        ).fetchone()
    else:
        row = connection.execute(
            "SELECT company_id FROM companies WHERE name = %s ORDER BY company_id LIMIT 1",
            (company["name"],),
        ).fetchone()
    if row:
        return row["company_id"]
    return connection.execute(
        """
        INSERT INTO companies (name, street, city, postal_code, country, vat_number)
        VALUES (%(name)s, %(street)s, %(city)s, %(postal_code)s, %(country)s, %(vat_number)s)
        RETURNING company_id
        """,
        company,
    ).fetchone()["company_id"]


class RequestHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(FRONTEND_DIR), **kwargs)

    def end_headers(self):
        # Make the browser re-check files on every load, so edits show up immediately.
        self.send_header("Cache-Control", "no-cache")
        super().end_headers()

    def do_GET(self):
        path = urlsplit(self.path).path
        if path == "/api/database":
            self.handle_database_request()
            return
        super().do_GET()

    def do_POST(self):
        if urlsplit(self.path).path == "/api/invoices/upload":
            self.handle_upload_request()
            return
        self.send_json(404, {"error": "Not found."})

    def handle_upload_request(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length == 0:
            self.send_json(400, {"error": "The uploaded file is empty."})
            return
        if length > MAX_UPLOAD_BYTES:
            self.send_json(413, {"error": "The file is too large (max 5 MB)."})
            return

        try:
            invoice = parse_invoice_xml(self.rfile.read(length))
        except InvoiceXmlError as error:
            self.send_json(400, {"error": str(error)})
            return

        try:
            with connect() as connection:
                exists = connection.execute(
                    "SELECT 1 FROM invoices WHERE invoice_number = %s",
                    (invoice["invoice_number"],),
                ).fetchone()
                if exists:
                    self.send_json(
                        409, {"error": f"Invoice {invoice['invoice_number']} already exists."}
                    )
                    return

                seller_id = find_or_create_company(connection, invoice["seller"])
                buyer_id = find_or_create_company(connection, invoice["buyer"])
                invoice_id = connection.execute(
                    """
                    INSERT INTO invoices (invoice_number, invoice_date, due_date, seller_id, buyer_id,
                                          tax_rate, payment_method, iban, bic)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                    RETURNING invoice_id
                    """,
                    (
                        invoice["invoice_number"], invoice["invoice_date"], invoice["due_date"],
                        seller_id, buyer_id, invoice["tax_rate"], invoice["payment_method"],
                        invoice["iban"], invoice["bic"],
                    ),
                ).fetchone()["invoice_id"]
                for item in invoice["items"]:
                    connection.execute(
                        """
                        INSERT INTO invoice_items (invoice_id, description, quantity, unit_price)
                        VALUES (%s, %s, %s, %s)
                        """,
                        (invoice_id, item["description"], item["quantity"], item["unit_price"]),
                    )
            # Leaving the "with" block commits everything at once (or nothing on error).
            self.send_json(
                201,
                {
                    "invoice_number": invoice["invoice_number"],
                    "items": len(invoice["items"]),
                },
            )
        except KeyError as error:
            logging.exception("Missing database configuration: %s", error)
            self.send_json(500, {"error": "Database configuration is incomplete."})
        except psycopg.Error:
            logging.exception("Could not save uploaded invoice")
            self.send_json(500, {"error": "Could not save the invoice to the database."})

    def handle_database_request(self):
        try:
            with connect() as connection:
                companies = connection.execute(
                    """
                    SELECT company_id, name, street, city, postal_code, country, vat_number
                    FROM companies
                    ORDER BY company_id
                    """
                ).fetchall()
                invoices = connection.execute(
                    """
                    SELECT i.invoice_id, i.invoice_number, i.invoice_date, i.due_date,
                           i.seller_id, i.buyer_id, i.tax_rate, i.payment_method, i.iban, i.bic
                    FROM invoices AS i
                    ORDER BY i.invoice_id
                    """
                ).fetchall()
                items = connection.execute(
                    """
                    SELECT item_id, invoice_id, description, quantity, unit_price
                    FROM invoice_items
                    ORDER BY item_id
                    """
                ).fetchall()

            for invoice in invoices:
                invoice["invoice_date"] = invoice["invoice_date"].isoformat()
                invoice["due_date"] = invoice["due_date"].isoformat()

            self.send_json(
                200,
                {
                    "companies": companies,
                    "invoices": invoices,
                    "invoice_items": items,
                },
            )
        except KeyError as error:
            logging.exception("Missing database configuration: %s", error)
            self.send_json(500, {"error": "Database configuration is incomplete."})
        except (psycopg.Error, ValueError):
            logging.exception("Could not load database records")
            self.send_json(500, {"error": "Could not read the database."})

    def send_json(self, status, data):
        payload = json.dumps(data, default=decimal_to_float).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


def decimal_to_float(value):
    if isinstance(value, Decimal):
        return float(value)
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    server = ThreadingHTTPServer(("127.0.0.1", 8000), RequestHandler)
    print("Open http://127.0.0.1:8000/invoices.html")
    server.serve_forever()
