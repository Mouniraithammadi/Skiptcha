# from browser import Browser

# # Firefox, visible, full stealth, human delays on
# b = Browser(headless=False, os_name="windows", locale="en-US",
#                  timezone="America/New_York")   
# html = b.run_url("https://www.g2.com/products/jobber/reviews", wait_until_load=True)
# print(html.status_code)

from curl_cffi import requests

session = requests.Session(impersonate="chrome124")

# First request — like visiting Google first
r = session.get("https://www.google.com/search?q=how+to+connect+brave+with+antigravity&sxsrf=AKL5yDjUy3InN9L2DRAALjj1dHxRy1fvHQ%3A1795366355518")

# Then navigate to target — cookies, session state all maintained
# r = session.get(
#     "https://www.g2.com/products/jobber/reviews",
#     headers={
#         "Referer": "https://www.google.com/",
#         "Accept-Language": "en-US,en;q=0.9",
#     }
# )
print(r.status_code)
open("google.html", "w").write(r.text)