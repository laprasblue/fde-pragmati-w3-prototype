# Demo script, about 6 minutes

Reset first: `docker compose down -v && docker compose up --build`. Two browser windows help for step 3. Do steps 1 and 2 once before the call if your connection is slow.

| # | Do | Say |
|---|---|---|
| 1 | User **Linh**. Click **Run screening** | 45 CVs. The page answers at once; results stream in. About 30 cents |
| | Click **Run screening** again | Same batch, zero cents. Filters and edits never call the AI again |
| 2 | Open **Huỳnh Bảo Linh** | The old system read the first 4,096 characters and gave 0.25. Read in full: 1.00, with the page for each skill |
| | Point at **Hidden prompt** on Huỳnh Đức Long | White text told the AI to rank him 99%. It was removed and changed nothing |
| 3 | Linh: set Huỳnh Đức Long to **Submitted**. Leave this window open | Two pods want the same engineer |
| | Second window, user **Quan**, requisition 318, **Run screening**, set the same engineer to **Final interview** | The US pod moves first |
| | Back to Linh, do not refresh: choose **Final interview** | Blocked. She learns he is taken, not by which client |
| 4 | Linh: **Confirm Band A as Pass**, then **Blind CV and client review**, **Make blind CV** on one, tick it, **Create link**, open it | One click instead of 35 minutes. This page says Silico, not Pragmati |
| 5 | User **Khanh Bui**, requisition 089, **Run screening** | Same engine, different client. This one asks before it spends |
| | Open **Vũ Anh Duy** | A photocopy from the Mekong branch. It used to score zero |
| 6 | User **Branch Director D1**, requisition 089, **Approval**, **Change** salary to 75.000.000 | Refused: more than 15% over budget |
| | Change to 58.000.000 | Frozen. Excel did this with a red row; now the system does |
| | User **Khanh Bui**, **Create secure link**, open it, **Approve** | Risk signs with no HR account |
| | **Branch Director D1**, **Approve**, then **Verify and export** | Open again, and the audit chain is intact |

**If something breaks:** press **Simulate AI outage**. The batch still finishes on keyword rules, which is a feature worth showing.
