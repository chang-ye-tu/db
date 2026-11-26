# 課程大綱

- **課程**：資料庫管理（2026 秋）
- **教科書**：教師編纂，九章與附錄 A–D、F。每章有一份完整內容與一份投影片（PDF），以及一份練習集（Colab notebook，每題有自動檢查，參考解答在 Colab 中預設收起）；連結見 [README](README.md)。
- **先修**：Python。附錄 A 整理本課用到的 Python；第 1 章練習集的題 A 是 Python 自我測驗，不足的部分依它補讀附錄 A。
- **參考書**：
  - Silberschatz, Korth, Sudarshan, *Database System Concepts*, 7th ed.（章末 Practice Exercises 官方解答：https://www.db-book.com/）
  - Garcia-Molina, Ullman, Widom, *Database Systems: The Complete Book*, 2nd ed.
- **AI 政策**：鼓勵 AI 協作，但**要能解釋交出的每一行**；專題末尾附「AI 使用說明」。
- **專題繳交方式**：報告當天**現場以自己的 Colab 開啟報告**；報告結束後繳交最終版 `.ipynb`（方式另外公布）。

## 課程設計：前五章「用」，後四章「懂」

- **第 1–5 章：使用資料庫。** 為什麼要用資料庫（第 1 章），SQL（第 2、3 章），綱目設計（第 4 章），把 SQL 放進程式（第 5 章）。書中的 SQL 都在建置時實際執行，並對照 SQLite 與 PostgreSQL；第 2–5 章各有一節整理兩者的差異。指派的專題使用 SQLite 與 Gradio（詳 [projects.md](projects.md)）。
- **第 6–9 章：資料庫怎麼運作。** 儲存（第 6 章）、索引與排序（第 7 章）、查詢處理（第 8 章）、交易（第 9 章）。這四章在本課的教學用引擎 minidb（純 Python，本 repo 的 [`engine/`](engine/)）上逐層建造，每一層都和 SQLite、PostgreSQL 的實際做法對照；練習集有幾題就是引擎在該章版本留下的空缺；引擎每章一個版本（標籤 `u06`–`u09`）。
- **附錄**：A–D 是各章用到的預備知識（Python、演算法與資料結構、作業系統、形式語言）；F 說明專題如何產生合成資料。
- 每章的投影片是一次 150 分鐘的課；完整內容另有證明、習題與詳解。

## 評分

| 項目 | 佔比 | 內容 |
|---|---|---|
| **專題** | **70%** | 詳 [projects.md](projects.md) |
| **平時** | **30%** | 課堂出席與作業等 |

## 各章大綱

### 第 1 章　程式為何要用資料庫

[完整內容](pdf/u01-text.pdf)・[投影片](pdf/u01-slides.pdf)・[練習集](exercises/u01.ipynb)

- 檔案的三種失效；第一個資料庫程式；資料模型與資料庫系統的發展；選擇系統；本書的編排。
- 練習集 7 題：Python 自我測驗、讀改寫的用戶端、審查 AI 寫的草稿、有約束的表、修正 SQL 注入、把 CSV 檔載入有約束的表、在一個交易裡換課。

### 第 2 章　表與單表查詢

[完整內容](pdf/u02-text.pdf)・[投影片](pdf/u02-slides.pdf)・[練習集](exercises/u02.ipynb)

- 關聯、鍵與多重集合；寫入列與型別；查詢單一表；缺值與三值邏輯；彙總與分組；修改列；SQLite 與 PostgreSQL。
- 查詢以句型（pattern）整理：篩選、排序與前 N 個、依規則分類、缺值、全表與每組彙總、篩選組、條件計數與比率、區間分布、條件修改等。
- 練習集 13 題：鍵與型別；十一個句型各一題，每題分成讀、寫與找錯；用 Python 寫三值邏輯與彙總。

### 第 3 章　多個表的查詢

[完整內容](pdf/u03-text.pdf)・[投影片](pdf/u03-slides.pdf)・[練習集](exercises/u03.ipynb)

- 連接；外部連接與計數；半連接與反連接；集合運算與除法；視窗函數；命名的步驟與遞迴；SQLite 與 PostgreSQL。
- 練習集 18 題：連接的列數，十六個句型各一題（沿著關係查、保留沒有配對的、含零的每組計數、至少有一個、一個也沒有、每組前 N 名、累計與前後比較等），以及「輪到你」：為三對查詢各寫一個讓兩者結果不同的小資料庫。

### 第 4 章　綱目設計

[完整內容](pdf/u04-text.pdf)・[投影片](pdf/u04-slides.pdf)・[練習集](exercises/u04.ipynb)

- 實體、聯繫與表；函數相依；正規形與分解；約束與觸發器；綱目的測試與修改；SQLite 與 PostgreSQL。
- 案例是研討室預約，第 5–9 章沿用它的資料。
- 練習集 18 題：從規則到 DDL、閉包與候選鍵、正規形與分解、拒絕測試、觸發器，以及複習第 2、3 章的句型。

### 第 5 章　把 SQL 放進程式

[完整內容](pdf/u05-text.pdf)・[投影片](pdf/u05-slides.pdf)・[練習集](exercises/u05.ipynb)

- 資料層；Python 中的交易；競態與防護；測試；索引與執行計畫；有效率的查詢與腳本；備份與還原；SQLite 與 PostgreSQL。
- 專題共同要求中的資料層、交易與競態、測試、效能，都在本章示範一次。
- 練習集 17 題：使用者看得懂的訊息、寫成外層函數的交易、儲存點、強制競態下的預約、候補名單、資料層與它的測試、兩個慢的查詢、沒有 N+1 查詢的報表、keyset 分頁、備份與還原等。

### 第 6 章　儲存：檔案、頁、記錄與 buffer pool

[完整內容](pdf/u06-text.pdf)・[投影片](pdf/u06-slides.pdf)・[練習集](exercises/u06.ipynb)

- 檔案、頁與 I/O 的代價；記錄與 slotted page；heap file；buffer pool；替換策略；原則為什麼有效；SQLite 與 PostgreSQL。
- 引擎的第一層：pager、slotted page、heap file 與 buffer pool。
- 練習集 12 題：整理一頁、LRU 的選擇（引擎的兩個空缺），以及記錄的編碼、heap file 的頁數、CLOCK、SQLite 的葉頁、`fsync` 的代價等。

### 第 7 章　索引與排序：B+ tree 與外部合併排序

[完整內容](pdf/u07-text.pdf)・[投影片](pdf/u07-slides.pdf)・[練習集](exercises/u07.ipynb)

- B+ tree 的定義、搜尋與高度；插入與分裂；刪除：重新分配與合併；由下而上建樹；索引掃描讀取的 heap 頁；外部合併排序；SQLite 與 PostgreSQL 的 B-tree；索引原則為什麼有效。
- 引擎的第二層：B+ tree 索引與外部排序。
- 練習集 9 題：沿著葉鏈做範圍查詢、分裂一個葉（引擎的兩個空缺），以及由下而上建樹、外部排序的 run、為查詢建立索引、逐頁讀出 SQLite 的索引等。

### 第 8 章　查詢處理：剖析、規劃與執行

[完整內容](pdf/u08-text.pdf)・[投影片](pdf/u08-slides.pdf)・[練習集](exercises/u08.ipynb)

- 文法、剖析樹與抽象語法樹；名稱與邏輯計畫；執行運算子；最佳化器；為什麼編譯 SQL 很難；查詢原則為什麼有效。
- 引擎的第三層：剖析器、binder、planner 與 iterator 運算子。
- 練習集 11 題：連接子句、名稱解析、分組檢查、雜湊連接（引擎的四個空缺），以及運算式的語法樹、審查 AI 寫的八個敘述等。

### 第 9 章　交易：競爭控制與復原

[完整內容](pdf/u09-text.pdf)・[投影片](pdf/u09-slides.pdf)・[練習集](exercises/u09.ipynb)

- 交易與排程；latch 與鎖；死結；預寫日誌與復原；PostgreSQL 的多版本與隔離等級；PostgreSQL 的存取控制；原則的依據。
- 引擎的第四層：鎖管理、死結偵測、預寫日誌與當機復原。
- 練習集 10 題：擋住請求的交易、等待圖中的環、重做與撤銷（引擎的四個空缺），以及在 PostgreSQL 上的 SERIALIZABLE 與重試、備份與還原的演練等。

### 附錄

- [附錄 A　資料庫程式所用的 Python](pdf/p1-text.pdf)：物件與名稱、容器、控制流程與推導式、函數、例外、檔案、`with` 與 CSV、模組、類別與 decorator、iterator、generator 與 `with`、位元組與 `struct`。
- [附錄 B　演算法與資料結構](pdf/p2-text.pdf)：記號、計數與機率；陣列與鏈結串列；樹；搜尋；二元搜尋樹；排序；前序與後序走訪；雜湊表；無環的有向圖與拓樸排序。
- [附錄 C　作業系統](pdf/p3-text.pdf)：行程、執行緒與共用的狀態；主從式架構與 socket；檔案、緩衝區與 `fsync`；互斥鎖、條件變數與 GIL；作業系統中的死結。
- [附錄 D　形式語言](pdf/p4-text.pdf)：字母表、字串與語言；正規表示式與 token；有限自動機；文法與推導；剖析樹與歧義；分層的文法；遞迴下降。
- [附錄 F　合成資料](pdf/p6-text.pdf)：先寫假設，再寫程式；抽出事件；numpy 與 `sqlite3`；匯入與驗收。

## 授課時程（2026 秋）

本學期上課使用 [`notebooks/`](notebooks/) 的講義，教科書在學期中寫成。下表列出每週的講義，以及教科書中對應的章節。

| 日期 | 上課講義 | 教科書 |
|---|---|---|
| 09/10 | [U01 Python、資料處理與資料管理入門](notebooks/unit01.ipynb) | 第 1 章；附錄 A |
| 09/17 | [U02 SQL（一）：資料表、查詢與資料異動](notebooks/unit02.ipynb) | 第 2 章 |
| 09/24 | [U03 SQL（二）：多表查詢、分組與報表](notebooks/unit03.ipynb) | 第 2 章 §2.5；第 3 章 |
| 10/01 | [U04 從需求到可驗證的資料庫設計](notebooks/unit04.ipynb) | 第 4 章 |
| 10/08 | [U05 從資料庫到可以展示的應用](notebooks/unit05.ipynb) | 第 5 章；附錄 F |
| 10/15 | [U06 資料異動、競爭控制與儲存頁](notebooks/unit06.ipynb) | 第 4 章 §4.4；第 5 章 §5.3；第 6 章；第 9 章 §9.2–9.3、§9.6；附錄 C §C.1–C.2 |
| 10/22 | [U07 索引結構與工作負載效能](notebooks/unit07.ipynb) | 第 5 章 §5.5；第 7 章；附錄 B §B.4–B.5 |
| 10/29 | [U08 查詢處理與最佳化：打造迷你 SQL 引擎](notebooks/unit08.ipynb) | 第 8 章；附錄 D |
| 11/05 | [U09 交易、隔離、復原與備份驗收](notebooks/unit09.ipynb) | 第 5 章 §5.7；第 9 章 |
| 11/12–12/24 | 專題報告 I–VII | |

U01 的 NumPy／pandas 與 U05 的 Gradio 不在教科書中；Gradio 的寫法見 README 的教師示範專題。

### 專題報告 I–VII（11/12、11/19、11/26、12/03、12/10、12/17、12/24）

- 每人 15 分鐘（12 簡報含 demo ＋ 2 Q&A ＋ 1 換場），時間到即切；日期見教師寄送的題目 email。
- 現場用自己的 Colab 展示；報告結束後繳交最終版 `.ipynb`。

### 自學補充：[`notebooks/extra_modern.ipynb`](notebooks/extra_modern.ipynb)

OLTP vs OLAP、列式儲存與 DuckDB、LSM-tree 玩具實作、Redis／Mongo／圖資料庫速覽、SQLite JSON、向量資料庫與 embedding 檢索、Text-to-SQL 與 AI×DB。
