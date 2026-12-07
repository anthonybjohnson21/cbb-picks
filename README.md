# Courtside Edge Board: setup (about 15 minutes, one time)

After this, picks update by themselves three times a day and every pick is graded against the final score. You never download or upload anything again.

## 1. Make a GitHub account and lock it down
1. Go to github.com and click **Sign up**. Use a long password you do not use anywhere else.
2. Click your picture (top right) > **Settings** > **Password and authentication** > **Enable two-factor authentication**. Use an authenticator app. This is what keeps hackers out.

## 2. Make the repository (the folder that holds your project)
1. Click the **+** at the top right > **New repository**.
2. Name it `cbb-picks`. Choose **Public** (the free website needs this). Tick **Add a README file**. Click **Create repository**.

## 3. Upload the files
1. Unzip `cbb-picks.zip` on your computer.
2. In your new repository click **Add file** > **Upload files**.
3. Open the unzipped folder and select everything inside it (Ctrl+A), then drag it into the GitHub page. Folders should come with it. If GitHub shows only loose files, tell me and I'll give you another way.
4. Scroll down and click **Commit changes**.

## 4. Add the daily-job file
GitHub hides folders that start with a dot, so this one is done by hand.
1. In the repository click **Add file** > **Create new file**.
2. In the name box type exactly: `.github/workflows/daily.yml` (typing the slashes makes the folders).
3. Open `workflow/daily.yml` from the unzipped folder in Notepad, select everything, copy, and paste it into the big box on GitHub.
4. Click **Commit changes** > **Commit changes**.

## 5. Save your API key safely
1. In the repository click **Settings** > **Secrets and variables** > **Actions** > **New repository secret**.
2. Name: `CBBD_API_KEY` (exactly). Secret: paste your CollegeBasketballData key. Click **Add secret**.
The key is hidden from everyone, including visitors to the site. Never paste it into a file or into chat.

## 6. Turn on the website
1. **Settings** > **Pages**.
2. Under **Branch** choose `main` and the folder `/docs`, then click **Save**.
3. After a minute the page shows your address, like `https://YOURNAME.github.io/cbb-picks/`. Bookmark it on your phone.

## 7. Run it the first time
1. Click the **Actions** tab. If asked, click **I understand my workflows, enable them**.
2. Click **Update picks** on the left, then **Run workflow** > **Run workflow**.
3. Wait 2 to 4 minutes. A green check means it worked. Open your website address.
If you see a red X, click it, open the red step, and paste what it says into chat.

## What happens after that
- 10:30 UTC (5:30 am Eastern): grades last night's games.
- 16:30 UTC (11:30 am Eastern) and 22:15 UTC (5:15 pm Eastern): fetches new lines and makes picks.
- Each pick is saved the first time it appears, with the line it had then. It is graded when the game ends. Nothing is edited afterward.
- Daily API use is about 9 requests.

## Reading the site
- **Spread** and **Over/Under**: the top 5, each with a score out of 10 and the rules behind it. Score 5 = one rule matched, 7 = two, 8 = three or more. The score reflects how well that group did in the past. It is not a win probability and nothing is a lock.
- **Record**: the real running record, split by score group. Break-even at -110 is 52.4%. Judge the system by this after a few hundred picks, not a few dozen.
- **Rules**: all 21 rules with their records.
- **My Bets**: your own bets in dollars. Saved in your browser only.

## Keeping it safe
- Anyone can read a public site, but only you can change it, because changes need your login and two-step code.
- If you ever want privacy, Settings > General > Danger zone > Change visibility. A private site needs a paid GitHub plan.
- If your key ever leaks, create a new one at collegebasketballdata.com and replace the secret in step 5.

## Next season
Nothing to change. The job figures out the season from the date. The rules came from 15 seasons of past games.
