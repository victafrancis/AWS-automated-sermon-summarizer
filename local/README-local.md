# Sermon audio on the home PC (private podcast)

The AWS Lambda still summarizes and emails every sermon. It also saves the summary text in its DynamoDB
record (`summary_html`). The home PC turns each new summary into an MP3 and publishes a private podcast feed
that only the family's Tailscale devices can reach.

```
AWS Lambda (EventBridge) -> email (unchanged)
          \-> DynamoDB record + summary_html
                    ^ read-only AWS CLI profile "sermon-audio"
Home PC: sermon_audio.py (Task Scheduler "Sermon audio")
          -> Kokoro on the GPU (Audiobook Maker's engine), voices alternate Heart / Michael
          -> D:\Sermons\audio\*.mp3 + D:\Sermons\feed.xml
          -> serve_feed.py on 127.0.0.1:8791 (Task Scheduler "Sermon feed server", at sign-in)
          -> Tailscale Serve: https://<pc-name>.<tailnet>.ts.net/sermons/feed.xml (tailnet only)
Phone: AntennaPod subscribed to that feed, Android Auto in the car
```

## Pieces

| File / thing | What it does |
| --- | --- |
| `sermon_audio.py` | One run: read DynamoDB, speak new summaries, rewrite the feed. `--test-html f --voice am_michael` makes a test MP3 in `D:\Sermons\test`; `--feed-only` rebuilds feed.xml |
| `serve_feed.py` | Serves only `feed.xml`, `cover.png` and `audio/*.mp3` (log and episodes.json stay private) |
| `D:\Sermons\episodes.json` | Episodes already made (the voice alternation counts these) |
| `D:\Sermons\log.txt` | Every run's result |
| Task "Sermon audio" | Sun 21:30, Mon 05:30, Mon 10:30, Tue 10:30 (runs only while the user is signed in) |
| Task "Sermon feed server" | Starts serve_feed.py at sign-in |
| Tailscale Serve | `/sermons -> http://127.0.0.1:8791` (`tailscale serve status`) |

Runs with Audiobook Maker's Python (`..\audiobook-converter\.venv\Scripts\python.exe`), which has Kokoro, torch
and ffmpeg. If the GPU has less than 2.5 GB free it waits up to 30 minutes, then leaves it for the next run.

## AWS access for the PC

The PC uses its own IAM user `sermon-audio-pc`, allowed only `dynamodb:Scan`/`GetItem` on the sermon table,
stored as the AWS CLI profile `sermon-audio`. Never give the PC the admin login permanently.

## Troubleshooting

- Nothing new in the app: read `D:\Sermons\log.txt`. "Could not read DynamoDB" = AWS profile problem.
- Feed not loading on the phone: Tailscale must be connected on the phone; `tailscale serve status` on the PC
  must show `/sermons`; the "Sermon feed server" task must be running.
- Remake an episode: delete its entry from `episodes.json` and its MP3, then run `sermon_audio.py`.
