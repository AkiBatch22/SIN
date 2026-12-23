const details = document.querySelector("#receipt-details");
const status = (section) => section?.querySelector("#order-status")?.dataset.state;
const isOpen = () => ["Requested", "Confirmed", "Missed"].includes(status(details));

async function refreshReceipt() {
  if (!isOpen()) return;
  try {
    const response = await fetch(window.location.href, { cache: "no-store" });
    if (response.ok) {
      const page = new DOMParser().parseFromString(await response.text(), "text/html");
      const latest = page.querySelector("#receipt-details");
      if (status(latest) && latest.innerHTML !== details.innerHTML) {
        details.replaceChildren(...latest.childNodes);
      }
    }
  } catch {
    // Keep the current receipt when the local connection is interrupted.
  }
  if (isOpen()) window.setTimeout(refreshReceipt, 5000);
}

if (isOpen()) window.setTimeout(refreshReceipt, 5000);
