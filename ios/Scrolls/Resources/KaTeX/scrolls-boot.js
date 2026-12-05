// Runs the bundled KaTeX over the math the scroll renderer marks up.
// throwOnError is off, so malformed TeX stays readable as its own source.
(function () {
  if (typeof katex === "undefined") { return; }
  function render(selector, displayMode) {
    var nodes = document.querySelectorAll(selector);
    for (var i = 0; i < nodes.length; i++) {
      var node = nodes[i];
      try {
        katex.render(node.textContent, node, { throwOnError: false, displayMode: displayMode });
      } catch (error) {
        /* leave the TeX source in place */
      }
    }
  }
  render(".math-inline", false);
  render(".math-display", true);
})();
