
User-agent: *
Disallow: /api
Disallow: /edit
Disallow: /account
Disallow: /merges
Disallow: /search
Disallow: /search/publishers
Disallow: /search/authors
Disallow: /search/inside
Disallow: /search/subjects
Disallow: /search/lists
Disallow: /advancedsearch
Disallow: /publishers
Disallow: /books/add
Disallow: /qrcode
Disallow: /partials
Disallow: */borrow*
Disallow: /*.rdf$

Sitemap: https://openlibrary.org/static/sitemaps/siteindex.xml.gz

User-agent: Baiduspider
Crawl-delay: 10

# Googlebot obeys only this group, not the * rules above. Keep /partials crawlable
# here: subject and publisher pages load their books from it.
User-agent: Googlebot
Disallow: /*.rdf$
Disallow: /account/login?
Disallow: /search?
Disallow: /search/*?
Disallow: /advancedsearch?
Disallow: /books/*/borrow$
Disallow: /books/*/borrow?
Disallow: /borrow/
Disallow: /*?m=
Disallow: /*&m=
Disallow: /*/edit$
Disallow: /*/edit?
Disallow: /*/widget$

User-agent: AhrefsBot
Crawl-delay: 10

User-agent: meta-externalagent
Crawl-delay: 10

User-agent: anthropic-ai
Crawl-delay: 10

User-agent: ClaudeBot
Crawl-delay: 10

User-agent: openai
Crawl-delay: 10

User-agent: ChatGPT
Crawl-delay: 10

User-agent: bingbot
Crawl-delay: 10

User-agent: Yandex
Crawl-delay: 10

User-agent: *bot
Crawl-delay: 10
