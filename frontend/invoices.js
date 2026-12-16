let invoices = [];

const money = new Intl.NumberFormat("ro-RO", {
  style: "currency",
  currency: "RON",
});

function escapeHtml(value) {
  return String(value ?? "").replace(
    /[&<>"']/g,
    (c) =>
      ({
        "&": "&amp;",
        "<": "&lt;",
        ">": "&gt;",
        '"': "&quot;",
        "'": "&#39;",
      })[c],
  );
}

async function loadInvoices() {
  const status = document.getElementById("status");
  try {
    const response = await fetch("/api/database");
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || "Could not load invoices.");

    const companies = new Map(
      data.companies.map((c) => [c.company_id, c.name]),
    );

    invoices = data.invoices.map((invoice) => {
      const items = data.invoice_items.filter(
        (item) => item.invoice_id === invoice.invoice_id,
      );
      const net = items.reduce(
        (sum, item) => sum + Number(item.quantity) * Number(item.unit_price),
        0,
      );
      const taxRate = Number(invoice.tax_rate);
      return {
        ...invoice,
        items,
        seller: companies.get(invoice.seller_id) || "-",
        buyer: companies.get(invoice.buyer_id) || "-",
        net,
        vat: (net * taxRate) / 100,
        total: net * (1 + taxRate / 100),
      };
    });

    status.textContent = `${invoices.length} invoices`;
    render();
  } catch (error) {
    status.textContent = error.message;
  }
}

function render() {
  const query = document.getElementById("search").value.trim().toLowerCase();
  const body = document.getElementById("invoice-body");
  const rows = invoices.filter((inv) =>
    [inv.invoice_number, inv.seller, inv.buyer].some((v) =>
      v.toLowerCase().includes(query),
    ),
  );

  if (rows.length === 0) {
    body.innerHTML =
      '<tr><td colspan="11" class="empty">No invoices found.</td></tr>';
    return;
  }

  body.innerHTML = rows
    .map(
      (inv) => `
    <tr class="invoice-row" data-id="${inv.invoice_id}">
      <td><strong>${escapeHtml(inv.invoice_number)}</strong></td>
      <td>${escapeHtml(inv.invoice_date)}</td>
      <td>${escapeHtml(inv.due_date)}</td>
      <td>${escapeHtml(inv.seller)}</td>
      <td>${escapeHtml(inv.buyer)}</td>
      <td class="num">${money.format(inv.net)}</td>
      <td class="num">${money.format(inv.vat)}</td>
      <td class="num"><strong>${money.format(inv.total)}</strong></td>
      <td>${registerSelect(inv)}</td>
      <td>${pvRegisterSelect(inv)}</td>
      <td><a href="/pv?id=${inv.invoice_id}" class="pv-link">PV</a></td>
    </tr>
    <tr class="details" id="details-${inv.invoice_id}" hidden>
      <td colspan="11">
        <table>
          <thead><tr><th>Description</th><th class="num">Qty</th><th class="num">Unit price</th><th class="num">Amount</th></tr></thead>
          <tbody>
            ${
              inv.items
                .map(
                  (item) => `
              <tr>
                <td>${escapeHtml(item.description)}</td>
                <td class="num">${Number(item.quantity)}</td>
                <td class="num">${money.format(item.unit_price)}</td>
                <td class="num">${money.format(item.quantity * item.unit_price)}</td>
              </tr>`,
                )
                .join("") ||
              '<tr><td colspan="4" class="empty">No items</td></tr>'
            }
          </tbody>
        </table>
        <p>Payment: ${escapeHtml(inv.payment_method)} · IBAN ${escapeHtml(inv.iban)} · BIC ${escapeHtml(inv.bic)}</p>
      </td>
    </tr>`,
    )
    .join("");
}

const REGISTERS = ["FEN", "BUGET", "BENEFICIARI"];

function registerSelect(inv) {
  const options = ['<option value="">—</option>']
    .concat(
      REGISTERS.map(
        (r) =>
          `<option value="${r}"${inv.register === r ? " selected" : ""}>${r}</option>`,
      ),
    )
    .join("");
  const title = inv.registered_at
    ? `Inregistrat la ${inv.registered_at}`
    : "Neinregistrat";
  return `<select class="register${inv.register ? " set" : ""}" data-id="${inv.invoice_id}" title="${title}">${options}</select>`;
}

const PV_REGISTERS = ["PVFEN", "PVBUGET", "PVBENEFICIARI"];

function pvRegisterSelect(inv) {
  const options = ['<option value="">—</option>']
    .concat(
      PV_REGISTERS.map(
        (r) =>
          `<option value="${r}"${inv.pv_register === r ? " selected" : ""}>${r}</option>`,
      ),
    )
    .join("");
  const title = inv.pv_registered_at
    ? `PV inregistrat la ${inv.pv_registered_at}`
    : "PV neinregistrat";
  return `<select class="register pv${inv.pv_register ? " set" : ""}" data-id="${inv.invoice_id}" title="${title}">${options}</select>`;
}

// Save an invoice's register in the database (register = null removes it).
async function saveRegister(invoiceId, register, url = "/api/invoices/register") {
  const response = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ invoice_id: invoiceId, register }),
  });
  const result = await response.json();
  if (!response.ok)
    throw new Error(result.error || "Could not save the register.");
}

// Show the FEN / BUGET / BENEFICIARI popup; resolves with the choice or null.
function askRegister(invoiceNumber) {
  const dialog = document.getElementById("register-dialog");
  document.getElementById("register-invoice").textContent =
    `Factura ${invoiceNumber}`;
  dialog.returnValue = "";
  dialog.showModal();
  return new Promise((resolve) => {
    dialog.addEventListener(
      "close",
      () =>
        resolve(
          REGISTERS.includes(dialog.returnValue) ? dialog.returnValue : null,
        ),
      { once: true },
    );
  });
}

// Show a Confirm / Anuleaza popup; resolves true only if Confirm was clicked.
function confirmBox(html) {
  const dialog = document.getElementById("confirm-dialog");
  document.getElementById("confirm-text").innerHTML = html;
  dialog.returnValue = "";
  dialog.showModal();
  return new Promise((resolve) => {
    dialog.addEventListener(
      "close",
      () => resolve(dialog.returnValue === "yes"),
      { once: true },
    );
  });
}

function confirmRegister(invoiceNumber, register, what = "facturii") {
  const invoice = `<strong>${escapeHtml(invoiceNumber)}</strong>`;
  // The server saves today's date as the registration date.
  const date = new Date().toLocaleDateString("ro-RO", {
    day: "2-digit",
    month: "2-digit",
    year: "numeric",
  });
  return confirmBox(
    register
      ? `Confirmi inregistrarea ${what} ${invoice} in registrul <strong>${register}</strong> cu data de inregistrare <strong>${date}</strong>?`
      : `Confirmi scoaterea ${what} ${invoice} din registru?`,
  );
}

document
  .getElementById("invoice-body")
  .addEventListener("change", async (event) => {
    const select = event.target.closest("select.register");
    if (!select) return;
    const inv = invoices.find(
      (i) => i.invoice_id === Number(select.dataset.id),
    );
    const isPv = select.classList.contains("pv");
    const what = isPv ? "procesului verbal al facturii" : "facturii";
    if (!(await confirmRegister(inv.invoice_number, select.value || null, what))) {
      // cancelled: put the dropdown back
      select.value = (isPv ? inv.pv_register : inv.register) || "";
      return;
    }
    select.disabled = true;
    try {
      await saveRegister(
        Number(select.dataset.id),
        select.value || null,
        isPv ? "/api/pv/register" : "/api/invoices/register",
      );
      await loadInvoices();
    } catch (error) {
      alert(error.message);
      select.disabled = false;
    }
  });

document.getElementById("invoice-body").addEventListener("click", (event) => {
  if (event.target.closest("select")) return; // choosing a register shouldn't open the details
  const pvLink = event.target.closest("a.pv-link");
  if (pvLink) {
    event.preventDefault(); // stay on this page instead of following the link
    openPv(pvLink.getAttribute("href"));
    return;
  }
  const row = event.target.closest("tr.invoice-row");
  if (!row) return;
  const details = document.getElementById(`details-${row.dataset.id}`);
  details.hidden = !details.hidden;
});

const pvDialog = document.getElementById("pv-dialog");
const pvFrame = document.getElementById("pv-frame");

function openPv(url) {
  pvFrame.src = url; // load the PV page inside the popup
  pvDialog.showModal();
}

document
  .getElementById("pv-close")
  .addEventListener("click", () => pvDialog.close());
pvDialog.addEventListener("close", () => {
  pvFrame.src = "about:blank";
});

document.getElementById("search").addEventListener("input", render);

document
  .getElementById("xml-file")
  .addEventListener("change", async (event) => {
    const input = event.target;
    if (input.files.length === 0) return;
    const addButton = document.getElementById("add-button");
    const results = document.getElementById("upload-results");
    results.replaceChildren();
    addButton.classList.add("busy");

    let added = 0;
    for (const file of input.files) {
      const line = document.createElement("li");
      try {
        const response = await fetch("/api/invoices/upload", {
          method: "POST",
          headers: { "Content-Type": "application/xml" },
          body: file,
        });
        const result = await response.json();
        if (!response.ok) throw new Error(result.error || "Upload failed.");
        line.className = "ok";
        line.textContent = `${file.name}: added invoice ${result.invoice_number} (${result.items} items)`;
        added++;
        // Ask for a register until it's confirmed or the user picks "Mai tarziu".
        let register = await askRegister(result.invoice_number);
        while (
          register &&
          !(await confirmRegister(result.invoice_number, register))
        ) {
          register = await askRegister(result.invoice_number);
        }
        if (register) {
          await saveRegister(result.invoice_id, register);
          line.textContent += ` — inregistrata in ${register}`;
        }
      } catch (error) {
        line.className = "error";
        line.textContent = `${file.name}: ${error.message}`;
      }
      results.appendChild(line);
    }

    addButton.classList.remove("busy");
    input.value = "";
    if (added) loadInvoices();
  });

loadInvoices();
