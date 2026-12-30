# Zenzlai

A tool for the lazy: it picks, downloads and tunes the AI models your computer can handle locally, so you don't have to.

**[Download for Windows](https://github.com/NadjibHr/Zenzlai/releases/latest/download/Zenzlai-Setup.exe)** · [Mac](#install)

![The chat in dark colours: a question, the answer with a piece of code, and the kept conversations on the left](.github/pictures/chat.png)

Running AI on your own computer normally means days of homework: working out which models fit your memory, finding the right engine for your graphics card, and trying command-line settings until it stops crashing and runs at a decent speed. Zenzlai does that part for you.

**You do three things:** double-click the installer, tick the models you want, wait for the downloads.

**Zenzlai does the rest:**

- checks your computer and tells you which models will run well on it, and which won't
- downloads the right engine for your hardware and the models you ticked
- tries different settings on each model and keeps the fastest ones that stay stable
- tests how good each model really is, so you don't have to take anyone's word for it
- gives you a chat in its own window (on a Mac, in your web browser) and picks the right model for each question

Your questions, conversations and files are never sent to the internet.

- Works on **Windows 10/11** (64-bit) and on **Macs with an Apple chip** (M1 or newer, macOS 13 or later)
- No account, no subscription, no terminal commands on Windows (one on a Mac), works offline once installed

## What this tool does

![The Models page in light colours: two installed models with their speed and memory, and the list of models to download](.github/pictures/models.png)

*The conversations in the pictures are examples. The speeds were measured on a computer with a 16 GB NVIDIA card; yours will be different.*

**Picks models for your computer**

- Detects your processor, memory, graphics card and free disk space
- Shows a catalogue of 18 models, with a search and filters for code, reasoning, chat and pictures. Each has one menu with its sizes: the one that is best for *your* machine first, and a verdict for each: **Fast**, **Works, slower** or **Won't fit**, with the reason in plain words.
- Keeps memory free for your other programs (Windows). On a computer with 32 GB, a model that would leave less than about 12 GB free is shown with a caution, and one that would leave less than 6 GB is never suggested. You can still install it, after a question. With less memory, the limits are lower
- Names the **most intelligent model your computer can run**. The ranking uses test scores published by the makers of the models; models without comparable scores are not ranked
- Starts with three simple choices: **Quick start** (one tiny model), **The smartest** (the best your computer can run) or **Everything** (one each for code, reasoning, chat and pictures). You can also choose the models one by one
- Includes uncensored models, never selected unless you choose them yourself
- Lets you add a model that is not in the catalogue: paste its Hugging Face address, pick a file, say what it is for. It is then downloaded, optimized and tested like the others.

**Downloads and installs them**

- Downloads the right engine for your machine (NVIDIA, AMD/Intel, processor only, or Apple chip) and the models you chose, into the folder you pick
- All downloads run at the same time. Each one has pause, continue and cancel, and says how much is left
- Resumes by itself if the connection drops or the download server is slow
- Tells you when there is a newer engine, the program that runs the models. Nothing changes until you press **Update**. The new one is checked and tried before it is used, and **Settings** has a button to go back to the one before
- If you close Zenzlai, what is downloaded is kept. The next time, unfinished downloads wait, paused, until you continue them

**Optimizes each model on your machine**

- Starts each model several times with different settings, measures its real speed while watching memory, and keeps the biggest conversation memory and the fastest settings that stay stable
- Leaves enough normal memory free for your other programs, and measures a close result a second time before it decides
- Shows every setting it tried with its measured speeds, which one was kept and why. **What was tried** in the menu of a model shows it again later
- Asks before it starts, and can be run again at any time. A model that has not been optimized is marked **Not optimised** and runs with safe default settings.

**Tests how good each model is**

- A **Test quality** button asks the model a fixed set of questions and grades the answers: reasoning (16 questions) and pictures (6 images)
- A code test (5 small programs) runs programs written by the model on your computer. It is ticked at the start for coding models and you can untick it; for other models you can tick it yourself
- Shows a score next to the speed, with a word for each: Good, Average or Weak
- Scores are rough: a short test can vary from one run to the next. Use it to tell good, average and weak apart, not to rank models precisely.

**Lets you chat**

- Picks the right model for each new conversation from your first message (code, reasoning, chat, pictures), or you choose one yourself. A picture goes to the smartest model that can read it, even if a smaller one is faster
- Voice input: speak your prompt in French or English; you switch it on or off in **Settings**
- Dark and light: Zenzlai follows your computer, or you choose one in **Settings**
- The moving lines above the text box show what the model is doing: loading, reading, thinking or writing. More lines mean a smarter model, and the colour shows what it does best.
- A **Thinking** setting for models that think before answering: **Off** answers at once, **Short** (the default) thinks briefly, **Long** thinks at length for hard problems. Your choice is remembered.
- Code in answers is coloured (C, C++, Arduino, Python, JavaScript, TypeScript, JSON and shell) and has its own **Copy** button
- What the model thought stands above its answer, under one line that opens
- **Copy** an answer, **ask again**, or **change your last question**: the new answer takes the place of the last one. Files that the model already changed stay changed
- Attach a picture (schematic, screenshot, photo) with the **+** button, for models that read images. Muse Glimmer 1.5 loads its picture part only while a conversation has a picture, because it answers more slowly with it
- A **Details** panel on the right shows how full the model's memory (its context) is, the speed and size of the last answer, and the model's settings; it stays closed until you open it
- **Compact**, in the **Details** panel, frees the model's memory in a long conversation: the model writes a summary of the conversation so far and continues from it and your last exchange. The summary is written by the model, so some details can be lost; you can open it to check.
- **Can keep your conversations, if you choose it.** The side bar asks you once, and nothing is kept before you answer. After **Keep them**, your conversations are listed there: open one and go on, search the titles, or delete one (**Undo** brings it back for 30 seconds)
- The list of models shows how each one scored in the quality test. **Chat** next to a model on the Models page loads it and brings you here
- One model is loaded at a time; closing the window stops it and frees the memory

**Keeps your projects apart with environments**

- An **environment** is like a workspace for one project. You create it and choose it at the top of the **Details** panel.
- Its **instructions** tell the model how to work there, for example what the project is about or how to answer
- Its **memory** is a list of short notes that you write yourself; they are sent with every message
- It can have a folder on your computer. **Attach a file**, under the **+** button, lists the text files in that folder, and the ones you pick are added to your message (up to 5 at a time)
- To show the list, Zenzlai looks at file names and sizes, and at the first lines of files whose name has no type (such as README). Unless you switch on the setting below, it reads only the files you attach and never changes the folder.
- **Let the model read and change files in this folder** (off until you switch it on): the model can then list, read and search the text files of the folder by itself while it answers. Each thing it does shows as a short line in the conversation.
- Every change needs your approval: when the model wants to create or change a file, it shows you the change first, and nothing is saved until you press **Apply**. **Refuse** tells the model no. After **Apply**, **Undo** puts things back as they were, as long as nothing else changed the file.
- The model never deletes files, never runs programs and never leaves the folder. Hidden files and folders such as `.git` or `node_modules` are left alone. Choosing another folder switches the setting off.
- Whether this works depends on the model. Small models often cannot manage it; Zenzlai then tells you, and you can attach files instead or choose a larger model.

**Stays private**

- The app only listens on your own computer (127.0.0.1); other devices on your network cannot reach it
- Zenzlai goes online for the downloads you start, to look up a model you add yourself, and once a day to ask GitHub whether there is a newer engine. **Look for newer versions** in **Settings** switches that last one off
- Your questions, conversations and files are never sent anywhere
- Conversations are not kept unless you choose it. If you do, your questions, the answers, the thoughts of the model, pictures and the text of attached files are written to the folder `conversations` in Zenzlai's data folder (by default `Zenzlai-data` in your personal folder). They stay on your computer, but they are not locked: anyone who can use your account on this computer can read them.
- You can change your mind at any time with **Keep conversations** in **Settings**. Switching it off deletes nothing: **Delete all conversations**, in the same place, does.
- **Export report** creates a text file about your computer and settings to send when something goes wrong; it says how many conversations are kept, never their titles or their text

**Cleans up after itself**

- A model you remove can come back with **Undo** for 30 seconds, with its settings and scores. After that its files are deleted.
- It can be uninstalled like any other program. Your models stay until you delete their folder; on a Mac, the uninstaller asks and removes them too

## What this tool doesn't do

- **It does not make a model smarter.** A small model that fits a modest computer answers less well than a large one. The quality test shows you how well, roughly.
- **It does not make your computer faster.** Optimizing finds the best settings for the hardware you have; it cannot add memory or a graphics card.
- **It does not connect to online AI services.** No account with any online assistant is used, and there is no cloud fallback when a local model is too slow.
- **It does not search the internet or open links** for the models. They only know what they were trained on, what you type or attach and, if you allow it, the files in an environment's folder.
- **It does not keep your conversations unless you choose it.** Without your yes, a conversation lives in the window and is gone when you close it.
- **It does not guarantee the answers.** Local models make mistakes and can state wrong things with confidence. Check anything that matters.
- **It does not vouch for the models.** They come from Hugging Face and are made by other people. "Uncensored" and quality claims are their authors' claims.
- **It does not run several models at once**, and it is not a server for other devices or other people: only this computer can use it.
- **It does not create images, sound or video.** Models can read pictures and you can dictate by voice, but the answers are text.
- **It does not update itself.** To get a new version of Zenzlai, download it again and install it over the old one; your models and settings stay. Only the engine can be updated from inside the app. The model catalogue is the one shipped with your copy.
- **It does not work on Linux or on Intel Macs.**
- **It does not give exact scores or speeds in advance.** The "Fast" and "slower" verdicts are estimates from your memory size; the quality scores are rough and can vary from one run to the next.

## Download

- **Windows:** [Zenzlai-Setup.exe](https://github.com/NadjibHr/Zenzlai/releases/latest/download/Zenzlai-Setup.exe) (96 MB)
- **Mac:** click the green **Code** button at the top of this page, then **Download ZIP**

## Install

**Windows**

1. Open **Zenzlai-Setup.exe**. If Windows shows a blue "Windows protected your PC" screen, click **More info**, then **Run anyway**: Zenzlai has no paid signature
2. Click through the pages. No administrator password is needed
3. Zenzlai opens in its own window on the setup screens. Follow them.

**Mac**

1. Double-click the downloaded zip to extract it
2. Open **Terminal** (Applications > Utilities), type `xattr -dr com.apple.quarantine ` (with the space at the end), drag the extracted folder into the Terminal window, and press Return. This is needed once, because macOS blocks programs downloaded from the internet.
3. Double-click **Install.command** in the folder
4. Your browser opens on the setup screens. Follow them.

## Start it again, stop it

- **Windows:** open **Zenzlai** from the Desktop or the Start menu. Close the window to stop it.
- **Mac:** double-click **Start.command** in the Zenzlai folder. Your browser opens on the chat. Keep the Terminal window open while you use Zenzlai, and close it to stop. If Terminal asks whether to terminate the running process, click **Terminate**.

Stopping Zenzlai stops the AI model and frees the memory.

## Uninstall

**Windows**

1. Close Zenzlai.
2. Open **Settings > Apps > Installed apps**, find **Zenzlai**, and choose **Uninstall**.
3. This removes the program. Your models, settings and kept conversations stay in the folder `Zenzlai-data` in your personal folder, or in the one you chose during setup. Delete that folder too if you want the space back.

If you installed an earlier Zenzlai from the ZIP, use **Uninstall.cmd** in its folder. It works as described for the Mac; at the end, put the folder in the Recycle Bin.

**Mac**

1. Close the Zenzlai window.
2. In the Zenzlai folder, double-click **Uninstall.command**. If macOS blocks it, unblock it the same way as Install.command.
3. The window lists everything it is going to delete, with sizes. Nothing is deleted until you type `YES` and press Return. Anything else cancels.
4. It removes only what Zenzlai installed: the models it downloaded, its engine, voice and log files, the conversations you kept, its settings and your environments (never the folders you chose for them) and the program's own Python. Anything else it finds in those folders is kept, and the window lists what it keeps and why. If Zenzlai's settings file is missing, it cannot tell its own models from yours, so it keeps the folder and asks you to check it yourself.
5. The small helper called `uv` is removed only if Zenzlai installed it and you do not use it for anything else. If it was already on your computer, it is not touched.
6. When the window says so, close it and put the Zenzlai folder in the Trash.

**By hand**, if Uninstall does not work: stop Zenzlai, then delete the Zenzlai folder and the folder where the models are stored.

## If something goes wrong

Open the **Models** page and click **Report a problem**. It saves a report file about your computer and settings (no conversations) and opens the problems page of this project. Say what you were doing and attach the file. Nothing is sent unless you post it, and what you post there is public.

## What you need

- About 2 GB of free disk space for the program and its engine, plus the models you choose (from about 2 GB up to 40 GB each; the setup shows exact sizes)
- An internet connection for the installation and the model downloads
- No administrator password

## Where things go on your computer

| What | Where |
|---|---|
| The program, with its own Python | Windows: `%LOCALAPPDATA%\Zenzlai`. Mac: the folder you extracted |
| Models, engine, voice model, settings | the folder you choose during setup (by default `Zenzlai-data` in your personal folder) |
| The window's own notes (Windows) | `%LOCALAPPDATA%\app.zenzlai.desktop` |

## Good to know

- The code test runs small programs written by the model on your computer, for up to 5 seconds each. It is ticked by default for coding models and you can untick it. **Strict protection** is off by default and you can switch it on for each test. When it is off, the programs run freely: a badly behaved model's program could read, change or delete files on your computer. When it is on, each program is checked before it runs and is blocked from files, the network and other programs. This protection is strong but not perfect, and it refuses some good answers, which can lower the score.
- "Fast" and "slower" verdicts are estimates based on memory. The real speed is measured in the optimize step.
- Model quality and "uncensored" claims come from the models' authors. The quality test is there so you can check for yourself.

---

Made by Zenzlawi
