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
from registers_invoices import REGISTERS, build_register_xlsx, ensure_schema, set_register
import register_entries
import registers_pv
from registers_pv import REGISTERSPV, build_pv_register_xlsx, set_pv_register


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

    # Clean page URLs -> the HTML file that renders them
    PAGES = {
        "/invoices": "/invoices.html",
        "/pv": "/generate_pv.html",
    }
    # Old or bare URLs -> where they now live
    REDIRECTS = {
        "/": "/invoices",
        "/index.html": "/invoices",
        "/invoices.html": "/invoices",
        "/generate_pv.html": "/pv",
    }

    def do_GET(self):
        url = urlsplit(self.path)
        path = url.path

        if path == "/api/database":
            self.handle_database_request()
            return
        if path.startswith("/api/registers/") and path.endswith(".xlsx"):
            self.handle_register_download(path[len("/api/registers/"):-len(".xlsx")])
            return
        if path.startswith("/api/"):
            self.send_json(404, {"error": "Not found."})
            return
        if path in self.REDIRECTS:
            target = self.REDIRECTS[path] + (f"?{url.query}" if url.query else "")
            self.send_response(302)
            self.send_header("Location", target)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if path in self.PAGES:
            self.path = self.PAGES[path] + (f"?{url.query}" if url.query else "")
        super().do_GET()

    def list_directory(self, path):
        # Never show folder contents; a real app answers 404 instead.
        self.send_error(404, "Not found")
        return None

    def do_POST(self):
        path = urlsplit(self.path).path
        if path == "/api/invoices/upload":
            self.handle_upload_request()
            return
        if path == "/api/invoices/register":
            self.handle_register_request()
            return
        if path == "/api/pv/register":
            self.handle_pv_register_request()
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
                    "invoice_id": invoice_id,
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
                           i.seller_id, i.buyer_id, i.tax_rate, i.payment_method, i.iban, i.bic,
                           i.register, i.registered_at, i.pv_register, i.pv_registered_at,
                           -- "Nr. crt" of this PV in its register Excel
                           (SELECT e.number FROM register_entries AS e
                            WHERE e.register = i.pv_register
                              AND e.invoice_id = i.invoice_id) AS pv_number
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
                if invoice["registered_at"]:
                    invoice["registered_at"] = invoice["registered_at"].isoformat()
                if invoice["pv_registered_at"]:
                    invoice["pv_registered_at"] = invoice["pv_registered_at"].isoformat()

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

    def handle_register_request(self):
        """Body: {"invoice_id": 5, "register": "FEN" | "BUGET" | "BENEFICIARI" | null}"""
        try:
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(min(length, 10_000)) or b"{}")
            invoice_id = int(body["invoice_id"])
            register = body.get("register")
        except (ValueError, KeyError, TypeError):
            self.send_json(400, {"error": "Expected invoice_id and register."})
            return
        if register is not None and register not in REGISTERS:
            self.send_json(400, {"error": f"Register must be one of {', '.join(REGISTERS)}."})
            return
        try:
            with connect() as connection:
                if not set_register(connection, invoice_id, register):
                    self.send_json(404, {"error": f"Invoice {invoice_id} was not found."})
                    return
            self.send_json(200, {"invoice_id": invoice_id, "register": register})
        except (KeyError, psycopg.Error):
            logging.exception("Could not update the register")
            self.send_json(500, {"error": "Could not save the register."})

    def handle_pv_register_request(self):
        """Body: {"invoice_id": 5, "register": "PVFEN" | "PVBUGET" | "PVBENEFICIARI" | null}"""
        try:
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(min(length, 10_000)) or b"{}")
            invoice_id = int(body["invoice_id"])
            register = body.get("register")
        except (ValueError, KeyError, TypeError):
            self.send_json(400, {"error": "Expected invoice_id and register."})
            return
        if register is not None and register not in REGISTERSPV:
            self.send_json(400, {"error": f"Register must be one of {', '.join(REGISTERSPV)}."})
            return
        try:
            with connect() as connection:
                if not set_pv_register(connection, invoice_id, register):
                    self.send_json(404, {"error": f"Invoice {invoice_id} was not found."})
                    return
            self.send_json(200, {"invoice_id": invoice_id, "register": register})
        except (KeyError, psycopg.Error):
            logging.exception("Could not update the PV register")
            self.send_json(500, {"error": "Could not save the register."})

    def handle_register_download(self, register):
        if register in REGISTERS:
            build = build_register_xlsx
        elif register in REGISTERSPV:
            build = build_pv_register_xlsx
        else:
            self.send_json(404, {"error": "Unknown register."})
            return
        try:
            with connect() as connection:
                content = build(connection, register)
        except (KeyError, psycopg.Error):
            logging.exception("Could not build the register file")
            self.send_json(500, {"error": "Could not build the Excel file."})
            return
        self.send_response(200)
        self.send_header(
            "Content-Type", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        )
        self.send_header("Content-Disposition", f'attachment; filename="{register}.xlsx"')
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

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
    with connect() as connection:
        ensure_schema(connection)
        registers_pv.ensure_schema(connection)
        register_entries.ensure_schema(connection)
    server = ThreadingHTTPServer(("127.0.0.1", 8000), RequestHandler)
    print("Open http://127.0.0.1:8000/")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down.")
    finally:
        server.server_close()
