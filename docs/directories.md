# Local employer directories

Each full crawl adds local organizations before the existing employer plan runs. Both profiles use the same discoveries. The crawler still checks each posting for role, location, date and expiration. Never use a directory location to infer a job location.

| Directory | Coverage |
| --- | --- |
| [Angier](https://www.angierchamber.org/business-directory/?wpbdp_view=all_listings) and [Wilmington](https://www.wilmingtonchamber.org/list/) | Chamber members with a published site or member profile. Four Wilmington categories rotate per run. |
| [Lincoln County](https://lincolneda.org/industry-directory/) and [Monroe](https://www.developmonroe.com/existing-business) | County and city economic development lists of local industrial employers. |
| [Triangle East](https://triangleeastbusinesspark.com/), [Research Triangle Park](https://www.rtp.org/sitemap/) and [Innovation Quarter](https://www.innovationquarter.com/tenant-directory/) | Industrial park tenants, research companies and innovation district employers. |
| [Launch Chapel Hill](https://www.launchchapelhill.com/alumni) | Local startup alumni with business sites. Participation in the program does not prove the company still operates in town. |
| [NC Healthcare Association](https://www.ncha.org/about-us/ncha-members/) and [UNC System](https://www.northcarolina.edu/institutions/) | NC hospitals, universities and affiliated institutions. |
| [IPEDS](https://nces.ed.gov/ipeds/datacenter/data/HD2024.zip) and [CISA](https://github.com/cisagov/dotgov-data) | Active institutions in the 2024 national directory and city and county .gov domains. The IPEDS release is pinned. |
| [GLEIF](https://www.gleif.org/en/lei-data/gleif-api), [Colorado](https://data.colorado.gov/resource/4ykn-tg5h.json) and [Oregon](https://data.oregon.gov/resource/tckn-sxa6.json) | Active NC entities with an LEI, NC headquarters and NC registration authority RA000621. The other two state registries supply principal offices in NC. These cover part of the state registry. |

An optional UTF-8 CSV at `/private/nc-registrations.csv` inside the worker can supplement the public records. Use headers `name,city,state,status,website`. The last column is optional. Include only organizations with NC offices. Accepted statuses are active, current-active and good standing. Keep the file in the private input mount.

The worker keeps organization names, city, state, source and website or directory profile in `employers.sqlite3`. It excludes officer, phone, email and street address fields. For a name without a URL, the worker requires a normalized name match with a single known website domain and compatible location or exact distinctive brand. It never builds a domain from a business name. Unresolved names remain available for matching on future runs.

The worker reads up to two RTP, twelve Innovation Quarter and sixteen Wilmington profiles per run, starting with unseen profiles. Cached profiles become eligible again after 30 days. RTP has its own 60-second robots delay. Other services continue while it waits. Scrapy applies its existing public-address checks, robots policy and persistent backoff to all directory traffic. Short, missing or invalid snapshots retain the previous source or category. Each `directory/` event reports refresh status and any available counts. Counts can include retained data after an error.

To refresh just these directories while the scheduler is idle, run `docker compose exec -T crawler python directory_refresh.py /data` in the installed project with the worker profile enabled. Add `--source nc-hospitals` to check one source. The command updates the employer index only. It never touches the jobs queue, marks sites visited or sends a delivery. It exits unsuccessfully if any requested source fails.
