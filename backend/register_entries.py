"""Numbered register entries, shared by the invoice registers and the PV registers.

Every registration takes the next number in its register and keeps it forever.
Unregistering only empties the entry (invoice_id = NULL), so the Excel row stays
with its number and the following numbers never shift.
"""

# Which invoices columns hold each kind of register
COLUMN_PREFIX = {"invoice": "", "pv": "pv_"}


def ensure_schema(connection):
    """Create the entries table and number already-registered invoices/PVs.

    Run after the register columns exist. Safe to run on every start.
    """
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS register_entries (
            register      text NOT NULL,
            number        int  NOT NULL,
            invoice_id    int  REFERENCES invoices (invoice_id) ON DELETE SET NULL,
            registered_at date NOT NULL DEFAULT CURRENT_DATE,
            PRIMARY KEY (register, number)
        )
        """
    )
    # Registrations made before this table existed get numbers in their old order.
    connection.execute(
        """
        INSERT INTO register_entries (register, number, invoice_id, registered_at)
        SELECT r.register,
               COALESCE((SELECT MAX(e.number) FROM register_entries AS e
                         WHERE e.register = r.register), 0)
                 + ROW_NUMBER() OVER (PARTITION BY r.register
                                      ORDER BY r.registered_at, r.invoice_id),
               r.invoice_id,
               COALESCE(r.registered_at, CURRENT_DATE)
        FROM (
            SELECT invoice_id, register, registered_at FROM invoices
            UNION ALL
            SELECT invoice_id, pv_register, pv_registered_at FROM invoices
        ) AS r
        WHERE r.register IS NOT NULL
          AND NOT EXISTS (SELECT 1 FROM register_entries AS e
                          WHERE e.register = r.register AND e.invoice_id = r.invoice_id)
        """
    )


def set_entry(connection, kind, invoice_id, register):
    """Move an invoice (kind="invoice") or its PV (kind="pv") into a register,
    or out of it with register=None. Returns False if the invoice doesn't exist."""
    prefix = COLUMN_PREFIX[kind]
    row = connection.execute(
        f"SELECT {prefix}register AS register FROM invoices WHERE invoice_id = %s FOR UPDATE",
        (invoice_id,),
    ).fetchone()
    if row is None:
        return False
    old = row["register"]
    if old == register:
        return True

    if old is not None:
        # Leave the old row in place with its number, just empty.
        connection.execute(
            "UPDATE register_entries SET invoice_id = NULL WHERE register = %s AND invoice_id = %s",
            (old, invoice_id),
        )
    if register is not None:
        # One registration at a time per register, so two never get the same number.
        connection.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (register,))
        connection.execute(
            """
            INSERT INTO register_entries (register, number, invoice_id)
            SELECT %s, COALESCE(MAX(number), 0) + 1, %s
            FROM register_entries WHERE register = %s
            """,
            (register, invoice_id, register),
        )
    connection.execute(
        f"""
        UPDATE invoices
        SET {prefix}register = %s,
            {prefix}registered_at = CASE WHEN %s::text IS NULL THEN NULL ELSE CURRENT_DATE END
        WHERE invoice_id = %s
        """,
        (register, register, invoice_id),
    )
    return True
