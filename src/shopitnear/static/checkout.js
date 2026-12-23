const deliveryTime = document.querySelector("#window_id");
const deliveryPreview = document.querySelector("#checkout-window-preview");
const languageSwitch = document.querySelector("#language-switch");

if (deliveryTime && deliveryPreview) {
  const updateDeliveryTime = () => {
    const selection = deliveryTime.selectedOptions[0];
    const id = selection?.value;
    deliveryPreview.textContent = id ? selection.textContent.trim() : "";

    if (languageSwitch) {
      const switchUrl = new URL(languageSwitch.href);
      if (id) switchUrl.searchParams.set("window_id", id);
      else switchUrl.searchParams.delete("window_id");
      languageSwitch.href = switchUrl.href;
    }

    const reviewUrl = new URL(window.location.href);
    if (reviewUrl.pathname === "/checkout" && id && reviewUrl.searchParams.get("window_id") !== id) {
      reviewUrl.searchParams.set("window_id", id);
      window.history.replaceState(null, "", reviewUrl);
    }
  };
  deliveryTime.addEventListener("change", updateDeliveryTime);
  updateDeliveryTime();
}
