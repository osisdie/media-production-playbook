# Calm background music QC — 整晚播放也不會嚇到人的背景音樂

> 工作、讀書、睡覺時播放的長時間（例如 1 小時）背景音樂，最重要的是**不能嚇到人**：沒有突然變大聲、沒有短促重擊、沒有尖銳的金屬聲，也沒有「停一下又突然回來」。AI 生成的曲子這幾種問題都很常見，而且單聽一兩分鐘不一定聽得出來。這份是一套從挑曲、修音、剪接、串成歌單，到歌詞字幕和交付檢查的做法，工具在 [`scripts/music/`](../../scripts/music/)。生成音樂本身見 [beat-synced-launch-video](beat-synced-launch-video.md) 和 [local-ai-music-video](local-ai-music-video.md)。範例用的是虛構的一集 `rainy-cafe`。

## TL;DR

| 問題 | 結論 |
|---|---|
| 什麼聲音會嚇到人？ | 突然變大聲（jump）、短促重擊（hit）、停頓後整個樂團以原音量回來（stop-and-snap），以及長時間聽下來像金屬聲的高音（鋼琴最高音域、鈴聲、音樂盒） |
| 高頻刺耳要怎麼修？ | **只用靜態的 EQ**（高頻 shelf＋low-pass），加一個**全頻、慢速**、以前 3 秒為基準的 startle limiter。**不要**用只作用在高頻、跟著每個音起伏的壓縮／限幅 |
| 哪些數字是門檻、哪些只是排名？ | jumps、hits、high %、stop-and-snap 是**門檻**；spikes、tings 在有刷子鼓、刷弦、人聲子音的曲子裡大多是正常起音，**只用來排名** |
| 生成的歌常常怎麼了？ | 提早唱完、停一下、再開始一段大聲的新樂句。要在**歌真正結束的地方**剪掉，並保留手動覆寫（`cuts.json`）和排除（`exclude.txt`） |
| 有人聲的歌單？ | 每首歌在第一句前約 3 秒開始、整小時以一首歌開場、歌與器樂交替、交叉淡化 4 秒 |
| 交付時？ | AAC 編碼會讓 true peak 升高約 1 dB：先留餘裕、4 倍超取樣限幅後再編碼，**量編碼後的檔案** |
| 最後誰說了算？ | 自動門檻 → 一位不看你結論的獨立審查者 → 一段簡短的人耳試聽。訊號分析判斷不了音色（機器人聲、金屬感） |

## Pipeline — 流程

```
生成 10 首左右（歌＋器樂）
  └─► pick_tracks.py：量測 → exclude.txt → 門檻 → 排名 → 歌／器樂交替 → picks.txt
        └─► build_playlist.py --deharsh：每首剪到真正的結尾（cuts.json 優先）、人聲歌從第一句前 3 秒開始
              → 靜態 de-harsh EQ → 每首 -16 LUFS → startle limiter（每首一次）
              → 重複排到指定長度、4 秒交叉淡化 → startle limiter（整條再一次）→ -14 LUFS、TP -3 dBTP
              ├─► harsh_check.py --strict：整條成品再過一次門檻
              ├─► lyrics_captions.py：歌詞字幕（SRT＋WebVTT），對著同一條時間軸
              └─► remux_audio.py：4 倍超取樣限幅 → AAC → 量編碼後的 true peak ≤ -1.5 dBTP
                    └─► 獨立審查 → 人耳試聽 → 上傳
```

```bash
M=music/rainy-cafe                       # song-a-s1.wav, song-b-s1.wav, bossa-s1.wav, guitar-s1.wav, ...
python3 scripts/music/pick_tracks.py $M --keep 8 --deharsh          # -> $M/picks.txt, $M/check.txt
python3 scripts/music/build_playlist.py --tracks $(sed "s#^#$M/#" $M/picks.txt) \
    --seconds 3600 --out build/rainy-cafe/soundtrack.wav --deharsh
python3 scripts/music/harsh_check.py build/rainy-cafe/soundtrack.wav --strict
python3 scripts/music/lyrics_captions.py --music-dir $M --soundtrack build/rainy-cafe/soundtrack.wav \
    --out out/rainy-cafe-1h.en                                       # optional, needs faster-whisper
python3 scripts/music/remux_audio.py --video build/rainy-cafe/picture.mp4 \
    --audio build/rainy-cafe/soundtrack.wav --out out/rainy-cafe-1h.mp4
```

## Scripts — 工具

全部只需要 Python 3、numpy、ffmpeg；歌詞與人聲起點另外需要 faster-whisper（選用）。

| 檔案 | 用途 |
|---|---|
| `harsh_check.py` | 量測 jumps／hits／high %／stops（門檻）與 spikes／tings（排名）；`--deharsh` 以交付時的處理後狀態量測；`--strict` 門檻不過就 exit 1；`--json` 輸出 |
| `pick_tracks.py` | 量測整個資料夾、套用 `exclude.txt`、門檻、排名、歌與器樂交替、同一首歌的 take 不相鄰，寫 `picks.txt` 和 `check.txt` |
| `deharsh.py` | 靜態 de-harsh 濾波鏈（慢速全頻壓縮、5 kHz −6 dB high shelf、8 kHz low-pass ×2） |
| `soften.py` | startle limiter：峰值不得超過前 3 秒的參考值＋8 dB，參考值每秒最多上升 8 dB |
| `song_end.py` | 找歌真正結束的位置；`track_window()` 合併 `cuts.json` 與人聲起點，供建歌單與字幕共用 |
| `build_playlist.py` | 剪接、正規化、重複排列、交叉淡化、整條再過 limiter、最終響度 |
| `vocal_onset.py`、`asr.py` | 用 ASR 找每首歌的第一句（快取在 `<音樂資料夾>/asr/`） |
| `lyrics_captions.py` | 把已知歌詞對到 ASR 的字級時間，映射到歌單時間軸，輸出 SRT＋WebVTT |
| `remux_audio.py` | 把音軌換進影片（影像直接複製）、4 倍超取樣限幅、AAC、量編碼後的 true peak |
| `nature_bed.py` | 選用：用濾波雜訊做溪流／風／白噪底（沒有取樣、沒有授權問題、沒有瞬態） |

資料夾裡的約定檔案（都放在音樂檔旁邊）：

| 檔案 | 內容 |
|---|---|
| `cuts.json` | 手動覆寫剪接點：`{"bossa-s1.wav": 130, "song-a-s1.wav": {"start": 12.5, "end": 141}}`（數字＝只指定結尾） |
| `exclude.txt` | 人耳試聽否決的曲子，一行一個檔名 |
| `lyrics.json` | `{"song-a": {"lyrics": "[verse]\nRain on the window\n...", "language": "en"}}`，鍵是檔名去掉副檔名或去掉 `-sN` |
| `picks.txt` | `pick_tracks.py` 的輸出：排好順序的檔名 |

檔名以 `song` 開頭的視為人聲歌，其他視為器樂（可用 `MUSIC_SONG_PREFIX` 改）。faster-whisper 裝在另一個 venv 時，設定 `MUSIC_ASR_PYTHON=/path/to/venv/bin/python`，需要 ASR 的腳本會自動改用它執行；模型用 `MUSIC_ASR_MODEL`（預設 `small`）。

## Lessons — 學到的事

### 1. 高音域的音色聽久了是「金屬聲」
- 鋼琴最高的八度、鈴聲、鐘琴、音樂盒、celesta，單聽很好聽，**連續聽一小時**卻會被聽成一層金屬聲，睡覺時尤其明顯。
- 配器優先選中低音域：人聲、尼龍弦吉他、低音提琴、大提琴、柔和的 pad、刷子鼓。
- `harsh_check` 的 **high %**：2–6 kHz 裡有明確音高的峰值（比附近頻譜高 20 dB 以上，且和 2 kHz 以下的主體差不到 25 dB）佔有聲時間的比例。超過 3% 就不合格；以鋼琴為主的曲子實測常在 2–16%。

### 2. 不要用「只動高頻、跟著每個音起伏」的動態處理
- 曾經試過：4 kHz 分頻，高頻段加一個很快的壓縮器（0.1 ms attack、20:1）。量測數字漂亮（spikes 歸零），**聽起來反而更糟**：每個音起音時整個高頻段被壓下去、80–400 ms 後又回來，生成模型本來就有的細微高頻顆粒和固定的 4–6 kHz 音調線就跟著每個音一起「呼吸」，聽起來像一層金屬聲貼在旋律上。頻譜圖上看得到：每個起音處，原始檔是亮的直條，處理後變成暗的直條。
- 改用：
  - **靜態**的高頻處理：5 kHz −6 dB high shelf＋low-pass（人聲／刷子鼓 8 kHz，鋼琴／弦樂可到 11 kHz）。
  - **全頻、慢速**的 startle limiter（`soften.py`）：以**前 3 秒**的峰值分布（90 百分位）為參考，只允許高出 8 dB，參考值每秒最多上升 8 dB。大段落還是會進來，只是在一兩秒內「長出來」，而不是一下子打進來。
  - limiter **每首做一次，串好整條後再做一次**：每首單獨處理時看不到前一首，安靜的結尾接上強的開頭，交叉淡化處就可能出現跳大。

### 3. 門檻與排名要分開
- **門檻**（有就淘汰）：jumps（400 ms 響度比前 3 秒最大值高 10 dB 以上）、hits（10 ms 峰值比前 3 秒所有峰值高 12 dB 以上）、high % > 3、stop-and-snap 過多。
- **只排名**：spikes（4–16 kHz 突然跳高、而 1–4 kHz 沒跟著跳）、tings（高頻相對音樂主體突出）。在整體偏暗的混音裡，刷子鼓、刷弦、人聲的「s」「t」子音都會被算進去；拿它們當門檻會把好曲子全部刷掉，只拿來在合格的曲子裡挑最乾淨的。
- 有規律的質感（刷子鼓、沙鈴）聽一下就習慣了，只有孤立的事件才嚇人：同類事件在 ±4 秒內有 3 個以上就不計。

### 4. 在歌真正結束的地方剪
- 生成模型常在要求長度的七、八成就把歌唱完，停一下，然後**再開始一段大聲的新樂句**（比前面的安靜高 20–30 dB）。如果照檔案結尾做交叉淡化，這個重新開始就正好落在每個接點上。
- `song_end.py`：在檔案 75% 之後找第一個明顯的低谷（比中位響度低 20 dB、持續 0.4 秒以上），保留 0.6 秒的尾音後剪掉。
- 自動判斷不一定對：`cuts.json` 手動指定開始／結束；人耳否決的曲子寫進 `exclude.txt`，重跑時不會再被選回來。

### 5. Stop-and-snap 要另外抓
- 樂團突然停 0.4–0.8 秒，然後**以原來的音量**整個回來（或停頓後只剩一個清楚的「s」音），睡著的人會被嚇到。但它的音量沒有超過前 3 秒的最大值，jump 檢查完全看不到。
- `find_stops()`：響度比自己前 3 秒的中位數低 15 dB 以上、持續 0.35 秒以上，並在 1 秒內回到中位數 3 dB 以內，就算一次。每 150 秒超過 2 次就淘汰（這首歌一直停停走走）。

### 6. 有人聲的歌單，人聲要馬上出來
- 前奏太長，聽眾會以為這是純背景音樂。每首歌從**第一句歌詞前約 3 秒**開始（ASR 找第一個可信的字，`cuts.json` 的 start 優先）；生成時也可以在提示詞要求「vocals start right away, very short intro」。
- **ASR 會在器樂前奏上「聽到」不存在的字**：字幕來源署名、「Music」、「thanks for watching」、「subscribe」，而且機率可能很高（0.85）。直接取「第一個字」會停在前奏裡，歌一開頭還是 30 秒以上的器樂。`asr.first_sung_word()` 只接受不是這類填充詞、而且開頭的 4 秒內有至少 3 個非填充詞、平均機率 ≥ 0.5 的字（填充詞清單可用 `MUSIC_ASR_FILLER` 改）。
- 剪掉的開頭會加淡入：**開始點要比第一個字早至少一個淡入長度**，不然第一個字會被淡入吃掉。預設淡入 1 秒、提前 3 秒；用 `cuts.json` 手動指定 start 時也要留這個餘裕。
- 整小時**以一首歌開場**，歌與器樂交替，器樂數量不超過歌的數量（不會連續兩首器樂）。
- 同一首歌的不同 take（例如 `song-b-s2`、`song-b-s3`，歌詞相同）**不要相鄰**，歌單會重複播放，所以最後一首接回第一首也算。`pick_tracks.py` 在歌不多時（≤ 7 首）窮舉排列，找最接近排名順序的一種。
- 交叉淡化 **4 秒**：8 秒會讓上一首最後一句和下一首第一句疊在一起，兩個人聲同時唱。

### 7. AAC 會把 true peak 推高
- 人聲、刷子鼓這類素材，AAC 編碼後 true peak 常比 WAV 高約 1 dB（實測 −2.4 → −1.2 dBTP、−1.5 → −1.0 dBTP）。
- 所以 WAV 的 true peak 目標留在 −3 dBTP，進編碼器前再用 **4 倍超取樣**（192 kHz）限幅，最後**量編碼後的檔案**（`remux_audio.py` 預設要求 ≤ −1.5 dBTP）。不要只量 WAV。

### 8. 歌詞字幕
- 字幕文字一律用**寫好的歌詞**，不用 ASR 的文字（ASR 會聽錯字、同音字）。ASR 只提供時間。
- 每首歌在**原始音檔**上跑 ASR（整首一次＋30 秒視窗每 20 秒一次；Whisper 在長篇音樂上會漏句，短視窗補得回來），用動態規劃把歌詞行對上 ASR 的字（偏好照順序、允許副歌重複；中文用無聲調拼音比對，同音字也對得上）。
- 再照**和建歌單完全相同的時間軸**（剪接點、重複、交叉淡化）映射到成品上，並用 cross-correlation 抽查三個段落的起點，對不上就報錯（代表 picks／cuts 在建完歌單後被改過）。
- 幾個 ASR pass 對同一行的起點差超過 0.8 秒就**丟掉那一行**：少一行比錯一行好。
- WebVTT 加 `line:8%`，字幕在畫面上方，避開燒在畫面下方的文字。
- YouTube 上傳：YouTube Studio → 字幕 → 新增語言 → 上傳檔案 → 選「有時間碼」→ 上傳 `.vtt`。先在**不公開**的影片上預覽位置；如果位置設定被忽略（字幕仍在下方），改上傳 `.srt`，或把燒在畫面上的文字移開。

### 9. 審查流程：自動門檻 → 獨立審查 → 人耳
- 自動門檻（`pick_tracks.py`、`harsh_check.py --strict`、`remux_audio.py`）擋掉量得到的問題。
- 再交給一位**獨立審查者**（另一個人或另一個 agent）：給檔案和工具，但**不要給你的結論**，讓他自己量、自己聽，回報可疑的時間點。
- 最後一段簡短的人耳試聽（開頭、每個接點、隨機幾段）。訊號分析判斷不了音色：人聲像機器、樂器有金屬感、咬字怪，都只能靠耳朵。試聽清單寫清楚哪些還沒人聽過。

## Thresholds — 門檻預設值

| 量測 | 定義 | 預設 | 角色 |
|---|---|---|---|
| jumps | 400 ms 響度比前 3 秒最大值高 > 10 dB，且達到接近正常音量 | 0 | 門檻 |
| hits | 10 ms 峰值比前 3 秒所有峰值高 > 12 dB | 0 | 門檻 |
| high % | 2–6 kHz 有音高峰值佔有聲時間比例 | ≤ 3% | 門檻 |
| stops | stop-and-snap 次數 | ≤ 2／150 秒 | 門檻 |
| spikes | 4–16 kHz 比 2 秒中位數高 > 28 dB 且比中頻多跳 > 15 dB | — | 排名 |
| tings | 4–16 kHz 相對 4 kHz 以下主體，比整首中位數高 > 15 dB | — | 排名 |
| 成品 WAV | 整合響度／true peak | −14 LUFS／−3 dBTP | 交付 |
| 成品 mp4 | 編碼後 true peak | ≤ −1.5 dBTP | 交付 |

數字是在柔和的人聲、尼龍弦吉他、刷子鼓、低音提琴、lo-fi、鋼琴類生成曲上校準的；換類型時先拿幾首人耳覺得「好」和「嚇人」的曲子比對，再調門檻。

## Checklist — 交付前
- [ ] 每首入選曲都過了門檻（`check.txt` 存檔），人耳否決的寫進 `exclude.txt`
- [ ] 每首都剪在歌真正結束的地方；有疑問的用 `cuts.json` 手動指定
- [ ] 有人聲的歌單：以歌開場、歌與器樂交替、同一首歌的 take 不相鄰、每首人聲在幾秒內出現（第一個字沒被淡入吃掉）
- [ ] 整條成品 `harsh_check.py --strict` 通過
- [ ] 編碼後的 mp4 true peak ≤ −1.5 dBTP、響度符合平台規格
- [ ] 字幕是寫好的歌詞、時間對得上、位置避開畫面上的文字，在不公開影片上預覽過
- [ ] 獨立審查與人耳試聽都做過，可疑時間點都處理或記錄
