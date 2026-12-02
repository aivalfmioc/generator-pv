"""Parse e-invoice XML files (UBL / XRechnung and ZUGFeRD / CII) into plain dicts.

Tags are matched by local name, so namespace prefixes don't matter.
"""
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation


class InvoiceXmlError(ValueError):
    """The XML could not be read as an invoice; the message is shown to the user."""


def _local(tag):
    return tag.rsplit("}", 1)[-1]


def _find(element, path):
    """Find the first element matching a '/'-separated path of local names."""
    if element is None:
        return None
    current = [element]
    for name in path.split("/"):
        current = [child for parent in current for child in parent if _local(child.tag) == name]
        if not current:
            return None
    return current[0]


def _find_all(element, name):
    return [child for child in element if _local(child.tag) == name]


def _text(element, *paths):
    """Text of the first path that exists and isn't empty."""
    for path in paths:
        found = _find(element, path)
        if found is not None and found.text and found.text.strip():
            return found.text.strip()
    return None


def _decimal(value, field):
    try:
        return Decimal(value)
    except (InvalidOperation, TypeError):
        raise InvoiceXmlError(f"'{field}' is missing or not a number.") from None


def _iso_date(value, field):
    if not value:
        return None
    for fmt in ("%Y-%m-%d", "%Y%m%d"):
        try:
            return datetime.strptime(value[:10] if fmt == "%Y-%m-%d" else value[:8], fmt).date()
        except ValueError:
            pass
    raise InvoiceXmlError(f"'{field}' is not a valid date: {value}")


# UNTDID 4461 payment means codes
PAYMENT_MEANS = {
    "10": "Cash", "20": "Cheque", "30": "Bank transfer", "31": "Bank transfer",
    "42": "Bank transfer", "48": "Credit card", "49": "Direct debit",
    "54": "Credit card", "55": "Debit card", "58": "Bank transfer", "59": "Direct debit",
}


def _ubl_party(party):
    return {
        "name": _text(party, "PartyName/Name", "PartyLegalEntity/RegistrationName"),
        "street": _text(party, "PostalAddress/StreetName"),
        "city": _text(party, "PostalAddress/CityName"),
        "postal_code": _text(party, "PostalAddress/PostalZone"),
        "country": _text(party, "PostalAddress/Country/IdentificationCode"),
        "vat_number": _text(party, "PartyTaxScheme/CompanyID"),
    }


def _parse_ubl(root):
    payment_code = _text(root, "PaymentMeans/PaymentMeansCode")
    items = []
    for line in _find_all(root, "InvoiceLine"):
        items.append({
            "description": _text(line, "Item/Name", "Item/Description"),
            "quantity": _decimal(_text(line, "InvoicedQuantity"), "InvoicedQuantity"),
            "unit_price": _decimal(_text(line, "Price/PriceAmount"), "PriceAmount"),
        })
    return {
        "invoice_number": _text(root, "ID"),
        "invoice_date": _text(root, "IssueDate"),
        "due_date": _text(root, "DueDate", "PaymentMeans/PaymentDueDate"),
        "seller": _ubl_party(_find(root, "AccountingSupplierParty/Party")),
        "buyer": _ubl_party(_find(root, "AccountingCustomerParty/Party")),
        "tax_rate": _text(root, "TaxTotal/TaxSubtotal/TaxCategory/Percent",
                          "InvoiceLine/Item/ClassifiedTaxCategory/Percent"),
        "payment_method": PAYMENT_MEANS.get(payment_code, payment_code),
        "iban": _text(root, "PaymentMeans/PayeeFinancialAccount/ID"),
        "bic": _text(root, "PaymentMeans/PayeeFinancialAccount/FinancialInstitutionBranch/ID"),
        "items": items,
    }


def _cii_party(party):
    return {
        "name": _text(party, "Name"),
        "street": _text(party, "PostalTradeAddress/LineOne"),
        "city": _text(party, "PostalTradeAddress/CityName"),
        "postal_code": _text(party, "PostalTradeAddress/PostcodeCode"),
        "country": _text(party, "PostalTradeAddress/CountryID"),
        "vat_number": _text(party, "SpecifiedTaxRegistration/ID"),
    }


def _parse_cii(root):
    trade = _find(root, "SupplyChainTradeTransaction")
    agreement = _find(trade, "ApplicableHeaderTradeAgreement")
    settlement = _find(trade, "ApplicableHeaderTradeSettlement")
    payment_code = _text(settlement, "SpecifiedTradeSettlementPaymentMeans/TypeCode")
    items = []
    for line in _find_all(trade, "IncludedSupplyChainTradeLineItem"):
        items.append({
            "description": _text(line, "SpecifiedTradeProduct/Name"),
            "quantity": _decimal(_text(line, "SpecifiedLineTradeDelivery/BilledQuantity"), "BilledQuantity"),
            "unit_price": _decimal(_text(line, "SpecifiedLineTradeAgreement/NetPriceProductTradePrice/ChargeAmount"),
                                   "ChargeAmount"),
        })
    return {
        "invoice_number": _text(root, "ExchangedDocument/ID"),
        "invoice_date": _text(root, "ExchangedDocument/IssueDateTime/DateTimeString"),
        "due_date": _text(settlement, "SpecifiedTradePaymentTerms/DueDateDateTime/DateTimeString"),
        "seller": _cii_party(_find(agreement, "SellerTradeParty")),
        "buyer": _cii_party(_find(agreement, "BuyerTradeParty")),
        "tax_rate": _text(settlement, "ApplicableTradeTax/RateApplicablePercent"),
        "payment_method": PAYMENT_MEANS.get(payment_code, payment_code),
        "iban": _text(settlement, "SpecifiedTradeSettlementPaymentMeans/PayeePartyCreditorFinancialAccount/IBANID"),
        "bic": _text(settlement, "SpecifiedTradeSettlementPaymentMeans/PayeeSpecifiedCreditorFinancialInstitution/BICID"),
        "items": items,
    }


def parse_invoice_xml(data: bytes) -> dict:
    if b"<!DOCTYPE" in data or b"<!ENTITY" in data:
        raise InvoiceXmlError("XML files with DOCTYPE/ENTITY declarations are not accepted.")
    try:
        root = ET.fromstring(data)
    except ET.ParseError as error:
        raise InvoiceXmlError(f"The file is not valid XML ({error}).") from None

    kind = _local(root.tag)
    if kind == "Invoice":
        invoice = _parse_ubl(root)
    elif kind == "CrossIndustryInvoice":
        invoice = _parse_cii(root)
    else:
        raise InvoiceXmlError(
            f"Unknown invoice format <{kind}>. Expected UBL <Invoice> or CII <CrossIndustryInvoice>."
        )

    # Validate and normalise
    if not invoice["invoice_number"]:
        raise InvoiceXmlError("The invoice number is missing.")
    invoice["invoice_date"] = _iso_date(invoice["invoice_date"], "invoice date")
    if invoice["invoice_date"] is None:
        raise InvoiceXmlError("The invoice date is missing.")
    invoice["due_date"] = _iso_date(invoice["due_date"], "due date") or (
        invoice["invoice_date"] + timedelta(days=30)
    )
    invoice["tax_rate"] = _decimal(invoice["tax_rate"], "tax rate")
    for role in ("seller", "buyer"):
        if not invoice[role] or not invoice[role]["name"]:
            raise InvoiceXmlError(f"The {role} name is missing.")
    if not invoice["items"]:
        raise InvoiceXmlError("The invoice has no line items.")
    for number, item in enumerate(invoice["items"], start=1):
        if not item["description"]:
            raise InvoiceXmlError(f"Line item {number} has no description.")
    return invoice
