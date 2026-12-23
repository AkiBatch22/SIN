const search = document.querySelector("#product-search");
if (search) {
  const products = Array.from(document.querySelectorAll("[data-search]"));
  const empty = document.querySelector("#no-products");
  search.addEventListener("input", () => {
    const words = search.value.trim().toLocaleLowerCase().split(/\s+/);
    let visible = 0;
    for (const product of products) {
      const terms = product.dataset.search.toLocaleLowerCase();
      product.hidden = !words.every(word => terms.includes(word));
      if (!product.hidden) visible += 1;
    }
    empty.hidden = visible > 0;
  });
}
