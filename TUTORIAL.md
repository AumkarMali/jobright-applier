# Job Applier: step-by-step tutorial

Job Applier does the boring part of applying for jobs. It opens your newest jobs on Jobright, rewrites your resume to suit each one (without making anything up), fills in the application form, and sends it. It can also **wait for your OK before sending**, if you choose that.

You do not need to know any code.

---

## Before you start (5 minutes, once)

You need three things:

1. **A Jobright account** (free) at jobright.ai, with job matches set up.
2. **An AI key.** This is a long password that lets the app use an AI to rewrite your resume. The easiest free one is NVIDIA's:
   - Go to **build.nvidia.com** and sign up.
   - Open your profile menu and choose **API Keys**, then **Generate Key**.
   - Copy the key (it starts with `nvapi-`). Keep it private, like a password.
3. **Your resume and details** written down. You will paste them into the app in step 4.

---

## 1. Install

Download the file for your computer from the project's **Releases** page.

| You have | Download | How to open it |
|---|---|---|
| Windows | `JobApplier-windows-x64.exe` | Double-click. If Windows says "Windows protected your PC", click **More info**, then **Run anyway**. |
| Mac with Apple chip (M1 or newer) | `JobApplier-macos-arm64.dmg` | Open it, drag **Job Applier** into **Applications**. The first time, right-click the app and choose **Open**. |
| Linux | `JobApplier-linux-x86_64.AppImage` | Right-click, Properties, tick **Allow executing as a program** (or run `chmod +x` on it), then double-click. |

The apps are not "signed", which is why Windows and Mac show a warning. That is expected.

When it starts, a page opens in your web browser. **That page is the app.** It runs on your own computer, and nothing is shared with anyone.

> Linux note: if nothing happens, open a terminal in the folder and run the file with `--appimage-extract-and-run` after its name. This is needed on some systems without FUSE.

---

## 2. Set up the AI (the "Your AI" box)

1. **Provider:** choose **NVIDIA** (or any other listed service if you already have a key for one).
2. **API key:** paste your key.
3. **Model:** the box is filled in for you. Press **Find models** if you want to pick another.
4. Press **Test it**. After a short wait it says the AI works. The first test can take a minute or two on the free NVIDIA service, so be patient.
5. Press **Save**.

You can use any service that works like OpenAI (OpenAI, OpenRouter, Groq, Gemini, Ollama on your own computer, and others). Pick it from the Provider list, or type the address yourself.

---

## 3. Download the browser (once)

Find the **Get ready** list on the Home tab. If it says **Browser needs a one-time download**, press **Download browser** and wait until it says **Browser installed**. It is about 150 MB and only happens once.

---

## 4. Put in your details (the "My info" tab)

Open the **My info** tab. There are two boxes:

- **My info (profile):** your name, email, phone, work permission, expected salary and a short history. The app uses this to fill in forms.
- **My resume:** your full, honest resume. The AI **only rewords and reorders** what is here for each job. It never adds experience you do not have, so put everything true in this box.

**Shortcut:** under **Fill from my resume**, pick your resume (PDF, Word, LaTeX or text) and press **Fill in my info**. The AI fills both boxes. Check every line, add your work permission and salary, then press **Save** on each.

If you type it yourself, replace every `REPLACE_ME` with your own details, then press **Save** under each box. The app refuses to run while any `REPLACE_ME` is left. Anything you leave out is skipped. If a form asks for something it does not know, the app stops and asks you.

Each box shows an error message in plain words if something is missing.

---

## 5. Log in to Jobright (once)

Back on the **Home** tab, type your Jobright email and password and press **Log in** (the password is not saved). If you sign in with Google or LinkedIn, press **Open Jobright to log in** instead and log in in the window that opens, like normal (including any "I am not a robot" check, which only you should do). The page says **Login saved** when it is finished. You do not need to do this again unless Jobright logs you out.

---

## 6. Run it

On the **Home** tab, under **Apply**:

1. **How many jobs?** Start with **1**.
2. Choose **Ask me before sending** while you are getting to know it. **Send automatically** is selected to begin with.
3. Press **Start**.

What happens next:

1. The app picks your newest Jobright job and reads the description.
2. It writes a tailored resume (the **What it's doing** box says so). **This takes about 1 to 3 minutes** on a free AI, so go and get a drink.
3. It opens the company's application page and fills in the form.
4. A box appears: **check the form in the browser window**, read what it filled in, then press **Yes, send it** or **No, skip this job**.

With **Ask me before sending**, nothing is sent until you press **Yes, send it**. Only use **Send automatically** once you have watched it work several times and you trust it.

Companies already listed in your work history are skipped. To skip others, add a `## Skip Companies` section to **My info**. To try internships only, or to skip jobs that need a PhD, jobs from Dice or TikTok, or jobs that need an account, tick them there under **Jobs to skip**.

It closes website popups by itself, and lets the AI answer extra form questions using only your info. Those answers are marked **[AI - check this]**, so read them.

If a page has unusual buttons and the normal filler gets stuck, the AI reads the page and works it: clicking, typing and attaching your resume. It is not allowed to press the send button.

When it needs you:

- **CAPTCHA or employer login, in "Ask me" mode:** it waits. Do it in the browser window, then carry on in the app. A CAPTCHA tick box inside a form comes last: the app fills everything else first, so you only tick the box. In **Send automatically** mode, jobs with a CAPTCHA are skipped.
- **An Apply button it cannot get past, in "Ask me" mode:** press Apply yourself in the browser window until the employer's page shows, then carry on in the app.
- **A job it cannot finish:** it moves to the next one and lists what needs you at the end. It stops if three in a row get stuck.
- **A question only you can answer** (GPA, graduation date, citizenship, which office you want, and so on): see below.

When you ask for more than one job, it starts on the next resume while you look over the current application.

If it hits something it cannot do for you (a CAPTCHA, an unusual question, a login), it pauses and tells you what to do in the browser window. Do it there, then press **Done, carry on** (or **Stop the run** to give up on that job).

---

After sending, it checks by itself that the application arrived. **Sent? Check it** now means it could not tell: look for a confirmation email before trying that job again.

**Never twice:** it applies to each company once, ever. It cannot see applications you made somewhere else, so add those companies under `## Skip Companies` in **My info**. Or put LinkedIn's `Job Applications.csv` (from "Get a copy of your data") in a folder named `applied` inside the app's data folder.

If Jobright's link fails, it looks for the same role on the employer's own job board.

**Logging in by itself:** tick **Remember it** when you log in with your email and password. The password is kept unencrypted on this computer; **Forget saved password** removes it. Google or LinkedIn sign-in does not need this, the browser stays signed in. A Jobright security check still needs you, and you get a desktop notification.

## Questions for you

Many forms ask things the app must not guess. When that happens in **Send automatically** mode, that job is left unsent, and the Home tab says how many answers are missing.

The **My info** tab has general questions about you (phone, where you live, work permission, relocating, start date, pay...). One answer covers every way a form words it. Anything else a form asked is listed below them.

1. Answer them on **My info** and press **Save answers**.
2. Press **Start** again. The jobs that were waiting are tried again (as long as they are still in your newest jobs), and every later form that asks the same thing uses your answer.

The first few runs will ask the most. You can see or forget saved answers on the **My info** tab. If a form asks for a **transcript**, add the PDF there too.

Answer truthfully: questions about work permission, citizenship and export rules are legal statements.

---

## Getting a newer version

Press **Quit** in the old one, then open the new file. The version number is shown next to **Job Applier** at the top of the page. Your answers and settings are kept.

---

## 7. See your results

**Jobs so far** lists every job with its status (for example *Sent*, *skipped* or *failed*) and a link to the tailored resume PDF. If one failed or you want it redone, press **Try again** on that row. Jobs already sent are never redone.

**Stop** cancels a run. **Quit** (top right) closes the app. It also closes itself a few minutes after you close its browser tab.

---

## If something goes wrong

| What you see | What to do |
|---|---|
| "Browser needs a one-time download" | Press **Download browser** and wait. |
| "AI not set up" | Fill in **Your AI**, press **Test it**, then **Save**. |
| Test says the key is wrong (401 or 403) | Paste the key again. Check there is no extra space. Make sure it matches the provider you chose. |
| Test says the model was not found (404) | Press **Find models** and pick one from the list. |
| Test takes a very long time, or says the queue is busy | The free service is slow. Try again later, or switch to another provider. |
| "Your info needs fixing" | Open **My info** and read the message under the box. |
| "Jobright login not done yet" | Press **Open Jobright to log in**. |
| It stops and asks for something | Answer what is marked on the **My info** tab, or answer in the browser window. |
| The page says "Lost connection" | The app closed. Open it again. |

Your settings and files are kept here, so you can back them up:

- **Windows:** `%APPDATA%\jobright-applier`
- **Mac:** `~/Library/Application Support/jobright-applier`
- **Linux:** `~/.config/jobright-applier`

---

## Good to know

- **You stay in charge.** Choose **Ask me before sending** to see every application before it goes.
- **Always read what it filled in.** Check name, email, phone and work-permission answers before pressing **Yes, send it**. Wrong answers on an application can cost you the job.
- **Your key stays on your computer.** It is saved in a settings file on your machine and is never shown on the page. Treat it like a password. If you shared it by accident, make a new one on the provider's website.
- **Be gentle with the number of jobs.** Sites may slow you down or ask for a human check if you apply to many jobs very fast. A few at a time is safest.
- **It can make mistakes.** Forms differ a lot. If something looks off, press **No** and fix it yourself.
