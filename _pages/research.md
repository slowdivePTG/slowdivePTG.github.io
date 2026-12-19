---
layout:    page
permalink: "/research"
weight:    2
menutitle: Research
title:     Research
cards:     false
---

{% for group in site.data.research.groups %}
<h2 class="content-heading">{{ group.title }}</h2>
{% for card in group.cards %}
{% include research_card.html card=card %}
{% endfor %}
{% endfor %}

<div class="citation-maps-container" style="display: flex; flex-wrap: wrap; gap: 1rem; margin: 4rem auto 1rem auto; justify-content: center; width: 80%; max-width: 800px;">
  <div style="flex: 1; min-width: 300px; width: 100%;">
    {% include citation_globe.html map_id="collaborators" title="Collaborator Network" data_path="/assets/data/collaborators_land_matrix.json" %}
  </div>
  <div style="flex: 1; min-width: 300px; width: 100%;">
    {% include citation_globe.html map_id="citations" title="Citation Point Cloud" data_path="/assets/data/citing_land_matrix.json" %}
  </div>
</div>

<dialog class="figure-dialog" id="figure-dialog">
    <button type="button" class="figure-dialog-close" aria-label="Close">&#215;</button>
    <img alt="">
</dialog>

<script>
(function () {
    var dialog = document.getElementById('figure-dialog');
    if (!dialog || typeof dialog.showModal !== 'function') return;

    var full = dialog.querySelector('img');
    var close = dialog.querySelector('.figure-dialog-close');

    document.querySelectorAll('.research-figure-link').forEach(function (link) {
        link.addEventListener('click', function (event) {
            event.preventDefault();
            var thumb = link.querySelector('img');
            full.src = link.getAttribute('data-figure-full') || link.href;
            full.alt = thumb ? thumb.alt : '';
            dialog.showModal();
        });
    });

    close.addEventListener('click', function () { dialog.close(); });
    dialog.addEventListener('click', function (event) {
        if (event.target === dialog) dialog.close();
    });
})();
</script>
