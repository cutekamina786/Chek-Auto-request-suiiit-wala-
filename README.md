# Auto-ReqAccept-Bot

This Is A Telegram For Automatically Accept Chat Join Request With Broadcast & amp; Users Database Feature.


<details>
<summary><b>Vars and Details :</b></summary>

`API_ID` : Goto [my.telegram.org](https://my.telegram.org) To Obtain This.

`API_HASH` : Goto [my.telegram.org](https://my.telegram.org) To Obtain This.
  
`BOT_TOKEN` : Get The Bot Token From [@BotFather](https://telegram.dog/BotFather)

`ADMINS` : Your Telegram ID form @Tgraph_Multi_Bot click /id in this bot

`DB_URL` : MongoDB URI For [MongoDB](https://mongodb.com)

`PORT` : (Optional) Render sets this automatically, default `8080`

`UPDATES_URL` / `SUPPORT_URL` : (Optional) Button links in DM
</details>


<details>
<summary><b>Deploy On Render (Web Service)</b></summary>

1. New + > Web Service > connect your repo
2. Build Command: `pip install -r requirements.txt`
3. Start Command: `python bot.py`
4. Add env vars: `API_ID`, `API_HASH`, `BOT_TOKEN`, `ADMINS`, `DB_URL`
5. Health check path: `/health`

</details>

<details>
<summary><b>Admin Commands & Storage</b></summary>

`/users` : (Admin, bot ki DM me) total users + `users.txt` (name, username, user ID)

`/broadcast` : (Admin, bot ki DM me) kisi message ya album ko reply karke bhejo. Live progress, Cancel button aur end me `failed.txt` (reason ke saath) milta hai. Bot restart ho jaye to chalta broadcast ruk jaata hai.

`BROADCAST_RATE` (Optional, default `20` msg/sec) aur `BROADCAST_CONCURRENCY` (Optional, default `10`)

**Note:** Telegram ke rule ke hisaab se jis user ne bot start nahi kiya ya block kiya hai, usko broadcast nahi ja sakta.

Data MongoDB me save hota hai aur `users.json` me uski local copy rehti hai. `USERS_JSON` (Optional) se file ka path badal sakte ho. Render free plan par local file redeploy/restart pe mit sakti hai, startup pe MongoDB se dobara ban jaati hai.

</details>


# Made by: Smarty MS
