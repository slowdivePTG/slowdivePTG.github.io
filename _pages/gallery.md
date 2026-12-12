---
layout:    page
permalink: "/gallery"
weight:    100
menutitle: Gallery
title:     Photography & Writings
visible:   true
cards:     false
---

I am always fascinated by anything allowing me to <i>speak to myself</i> - all those *magical* and *pellucid* issues including **photography**, **classic & rock music** and **literature**. Some of my photos are posted on my **<u><a href = 'https://ptgcliu.myportfolio.com'> Adobe Portfolio</a></u>**. My new (non-academic and capricious) writings are posted below, including but not limited to travel journals and surrealistic thoughts.

{% assign sorted_cats = site.categories | sort %}
{% for category in sorted_cats %}
<h2 class="section-label">{{ category[0] }}</h2>
<div class="writing-list">
    {% assign sorted_posts = category[1] | reversed %}
    {% for post in sorted_posts %}{% unless post.draft %}
    <a class="writing-row" href="{{ post.url | relative_url }}">
        <span class="writing-title">{% if post.menutitle %}{{ post.menutitle }}{% else %}{{ post.title }}{% endif %}</span>
        <time class="writing-date" datetime="{{ post.date | date: '%Y-%m-%d' }}">{{ post.date | date: '%b %Y' }}</time>
    </a>
    {% endunless %}{% endfor %}
</div>
{% endfor %}
