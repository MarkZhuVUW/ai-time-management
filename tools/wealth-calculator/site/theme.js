// The single retained theme is applied before the page paints. Old preferences are migrated in parameters.mjs.
document.documentElement.dataset.theme="wuxia";
document.documentElement.setAttribute("data-night","");
document.querySelector('meta[name="theme-color"]')?.setAttribute("content","#161b24");
