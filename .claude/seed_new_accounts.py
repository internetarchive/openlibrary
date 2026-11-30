"""Seed a few brand-new dev accounts that edit right away, for /admin/new-accounts screenshots."""

import os
import sys
import time

import web
import yaml

sys.path.insert(0, "/openlibrary")
import infogami
from infogami import config

config.plugin_path += ["openlibrary.plugins"]
config.site = "openlibrary.org"
infogami.load_config("/openlibrary/conf/openlibrary.yml")
infogami.config.infobase_parameters = {"type": "ol"}
if config.get("infobase_config_file"):
    with open(os.path.join("/openlibrary/conf", config.infobase_config_file)) as f:
        config.infobase = yaml.safe_load(f)
infogami._setup()
site = web.ctx.site
web.ctx.ip = "127.0.0.1"
from openlibrary.utils.request_context import site as site_var, req_context, create_context_for_script
site_var.set(site)
req_context.set(create_context_for_script())

SUFFIX = str(int(time.time()))[-5:]
ACCOUNTS = [
    ("casinodeals", "Casino Deals", [f"Best Online Casino Bonus {n}" for n in range(1, 12)], 0),
    ("deltahelp", "Delta Help", ["Delta Airlines customer service number 1-888-314-1997"], 0),
    ("bookbarn", "Book Barn Deals", ["Cheap Textbooks Online", "Best Essay Writing Service", "Buy Followers Fast", "Crypto Profits Guide"], 1),
    ("readerjane", "Jane Reader", ["The Quiet Orchard", "Notes on a Small River"], 0),
    ("seoexpert", "SEO Expert", ["Top 10 Casino Bonuses", "Rank #1 on Google", "Loan Approval Today"], 2),
]

for name, display, titles, n_lists in ACCOUNTS:
    username = f"{name}{SUFFIX}"
    email = f"{username}@example.com"
    site.register(username=username, displayname=display, email=email, password="password123")
    site.activate_account(username=username)
    site.login(username, "password123")
    for title in titles:
        work_key = site.new_key("/type/work")
        ed_key = site.new_key("/type/edition")
        site.save_many(
            [
                {"key": work_key, "type": {"key": "/type/work"}, "title": title, **({"description": "Claim your bonus at www.bestcasino-bonus.vip"} if name == "casinodeals" else {})},
                {"key": ed_key, "type": {"key": "/type/edition"}, "title": title, "works": [{"key": work_key}]},
            ],
            comment="Added new book",
            action="add-book",
        )
        time.sleep(0.2)
    for i in range(n_lists):
        site.save(
            {"key": f"/people/{username}/lists/OL{SUFFIX}{i}L", "type": {"key": "/type/list"}, "name": f"Great deals {i + 1}"},
            comment="Created new list",
            action="lists",
        )
    site.logout() if hasattr(site, "logout") else None
    print("created", username, len(titles), "books")
