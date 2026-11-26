# 資料庫管理

- 📋 [課程大綱](syllabus.md)
- 🚀 [專題規範：題目與評分](projects.md)（教師指派題目・個人獨立完成・SQLite＋Gradio・15 分鐘簡報含 demo）
- 🎬 教師示範專題（完整程式；非指派題目）：[圖書館借閱管理系統](demo/library/)・[個人記帳分析 MoneyBook](demo/moneybook/)

## 教科書

教師編纂的教科書：每章一份完整內容與一份投影片（PDF），練習集可在 Colab 一鍵開啟，參考解答在 notebook 裡，在 Colab 中預設收起。第 6–9 章的練習集會安裝本 repo 的教學用引擎 [`engine/`](engine/)，每章一個版本。附錄 A–D 是各章用到的預備知識，附錄 F 說明專題如何產生合成資料。

| 章 | 完整內容 | 投影片 | 練習集 |
|---|---|---|---|
| 第 1 章　程式為何要用資料庫 | [PDF](pdf/u01-text.pdf) | [PDF](pdf/u01-slides.pdf) | [u01.ipynb](exercises/u01.ipynb) <a href="https://colab.research.google.com/github/chang-ye-tu/db/blob/master/exercises/u01.ipynb"><img src="https://colab.research.google.com/assets/colab-badge.svg" alt="Open In Colab"/></a> |
| 第 2 章　表與單表查詢 | [PDF](pdf/u02-text.pdf) | [PDF](pdf/u02-slides.pdf) | [u02.ipynb](exercises/u02.ipynb) <a href="https://colab.research.google.com/github/chang-ye-tu/db/blob/master/exercises/u02.ipynb"><img src="https://colab.research.google.com/assets/colab-badge.svg" alt="Open In Colab"/></a> |
| 第 3 章　多個表的查詢 | [PDF](pdf/u03-text.pdf) | [PDF](pdf/u03-slides.pdf) | [u03.ipynb](exercises/u03.ipynb) <a href="https://colab.research.google.com/github/chang-ye-tu/db/blob/master/exercises/u03.ipynb"><img src="https://colab.research.google.com/assets/colab-badge.svg" alt="Open In Colab"/></a> |
| 第 4 章　綱目設計 | [PDF](pdf/u04-text.pdf) | [PDF](pdf/u04-slides.pdf) | [u04.ipynb](exercises/u04.ipynb) <a href="https://colab.research.google.com/github/chang-ye-tu/db/blob/master/exercises/u04.ipynb"><img src="https://colab.research.google.com/assets/colab-badge.svg" alt="Open In Colab"/></a> |
| 第 5 章　把 SQL 放進程式 | [PDF](pdf/u05-text.pdf) | [PDF](pdf/u05-slides.pdf) | [u05.ipynb](exercises/u05.ipynb) <a href="https://colab.research.google.com/github/chang-ye-tu/db/blob/master/exercises/u05.ipynb"><img src="https://colab.research.google.com/assets/colab-badge.svg" alt="Open In Colab"/></a> |
| 第 6 章　儲存：檔案、頁、記錄與 buffer pool | [PDF](pdf/u06-text.pdf) | [PDF](pdf/u06-slides.pdf) | [u06.ipynb](exercises/u06.ipynb) <a href="https://colab.research.google.com/github/chang-ye-tu/db/blob/master/exercises/u06.ipynb"><img src="https://colab.research.google.com/assets/colab-badge.svg" alt="Open In Colab"/></a> |
| 第 7 章　索引與排序：B+ tree 與外部合併排序 | [PDF](pdf/u07-text.pdf) | [PDF](pdf/u07-slides.pdf) | [u07.ipynb](exercises/u07.ipynb) <a href="https://colab.research.google.com/github/chang-ye-tu/db/blob/master/exercises/u07.ipynb"><img src="https://colab.research.google.com/assets/colab-badge.svg" alt="Open In Colab"/></a> |
| 第 8 章　查詢處理：剖析、規劃與執行 | [PDF](pdf/u08-text.pdf) | [PDF](pdf/u08-slides.pdf) | [u08.ipynb](exercises/u08.ipynb) <a href="https://colab.research.google.com/github/chang-ye-tu/db/blob/master/exercises/u08.ipynb"><img src="https://colab.research.google.com/assets/colab-badge.svg" alt="Open In Colab"/></a> |
| 第 9 章　交易：競爭控制與復原 | [PDF](pdf/u09-text.pdf) | [PDF](pdf/u09-slides.pdf) | [u09.ipynb](exercises/u09.ipynb) <a href="https://colab.research.google.com/github/chang-ye-tu/db/blob/master/exercises/u09.ipynb"><img src="https://colab.research.google.com/assets/colab-badge.svg" alt="Open In Colab"/></a> |
| 附錄 A　資料庫程式所用的 Python | [PDF](pdf/p1-text.pdf) | | |
| 附錄 B　演算法與資料結構 | [PDF](pdf/p2-text.pdf) | | |
| 附錄 C　作業系統 | [PDF](pdf/p3-text.pdf) | | |
| 附錄 D　形式語言 | [PDF](pdf/p4-text.pdf) | | |
| 附錄 F　合成資料 | [PDF](pdf/p6-text.pdf) | | |

本學期上課用的 notebook 仍在 [`notebooks/`](notebooks/)，見下方授課時程（章次與授課時程的 U01–U09 不一一對應）。

## 參考書

- Beazley, D.
  - [Practical Python Programming](https://github.com/dabeaz-course/practical-python)
  - [Advanced Python Mastery](https://github.com/dabeaz-course/python-mastery)
- Silberschatz, A., Korth, H. F., Sudarshan, S., 2019. Database System Concepts. 7th ed., McGraw-Hill.（[章末 Practice Exercises 官方解答](https://www.db-book.com/)）
- Garcia-Molina, H., Ullman, J. D., Widom, J., 2008. Database Systems: The Complete Book. 2nd ed., Pearson.

## 授課時程

| 上課時間 | 課程進度 | Colab |
|----------|----------|-------|
| 09/10 | [U01 Python、資料處理與資料管理入門](notebooks/unit01.ipynb) | <a href="https://colab.research.google.com/github/chang-ye-tu/db/blob/master/notebooks/unit01.ipynb"><img src="https://colab.research.google.com/assets/colab-badge.svg" alt="Open In Colab"/></a> |
| 09/17 | [U02 SQL（一）：資料表、查詢與資料異動](notebooks/unit02.ipynb) | <a href="https://colab.research.google.com/github/chang-ye-tu/db/blob/master/notebooks/unit02.ipynb"><img src="https://colab.research.google.com/assets/colab-badge.svg" alt="Open In Colab"/></a> |
| 09/24 | [U03 SQL（二）：多表查詢、分組與報表](notebooks/unit03.ipynb) | <a href="https://colab.research.google.com/github/chang-ye-tu/db/blob/master/notebooks/unit03.ipynb"><img src="https://colab.research.google.com/assets/colab-badge.svg" alt="Open In Colab"/></a> |
| 10/01 | [U04 從需求到可驗證的資料庫設計](notebooks/unit04.ipynb) | <a href="https://colab.research.google.com/github/chang-ye-tu/db/blob/master/notebooks/unit04.ipynb"><img src="https://colab.research.google.com/assets/colab-badge.svg" alt="Open In Colab"/></a> |
| 10/08 | [U05 從資料庫到可以展示的應用](notebooks/unit05.ipynb) | <a href="https://colab.research.google.com/github/chang-ye-tu/db/blob/master/notebooks/unit05.ipynb"><img src="https://colab.research.google.com/assets/colab-badge.svg" alt="Open In Colab"/></a> |
| 10/15 | [U06 資料異動、競爭控制與儲存頁](notebooks/unit06.ipynb) | <a href="https://colab.research.google.com/github/chang-ye-tu/db/blob/master/notebooks/unit06.ipynb"><img src="https://colab.research.google.com/assets/colab-badge.svg" alt="Open In Colab"/></a> |
| 10/22 | [U07 索引結構與工作負載效能](notebooks/unit07.ipynb) | <a href="https://colab.research.google.com/github/chang-ye-tu/db/blob/master/notebooks/unit07.ipynb"><img src="https://colab.research.google.com/assets/colab-badge.svg" alt="Open In Colab"/></a> |
| 10/29 | [U08 查詢處理與最佳化：打造迷你 SQL 引擎](notebooks/unit08.ipynb) | <a href="https://colab.research.google.com/github/chang-ye-tu/db/blob/master/notebooks/unit08.ipynb"><img src="https://colab.research.google.com/assets/colab-badge.svg" alt="Open In Colab"/></a> |
| 11/05 | [U09 交易、隔離、復原與備份驗收](notebooks/unit09.ipynb) | <a href="https://colab.research.google.com/github/chang-ye-tu/db/blob/master/notebooks/unit09.ipynb"><img src="https://colab.research.google.com/assets/colab-badge.svg" alt="Open In Colab"/></a> |
| 11/12 | 專題報告 I   | |
| 11/19 | 專題報告 II  | |
| 11/26 | 專題報告 III | |
| 12/03 | 專題報告 IV  | |
| 12/10 | 專題報告 V   | |
| 12/17 | 專題報告 VI  | |
| 12/24 | 專題報告 VII | |

自學補充：[extra 現代資料庫速覽（NoSQL・LSM・列式・向量・Text-to-SQL）](notebooks/extra_modern.ipynb) <a href="https://colab.research.google.com/github/chang-ye-tu/db/blob/master/notebooks/extra_modern.ipynb"><img src="https://colab.research.google.com/assets/colab-badge.svg" alt="Open In Colab"/></a>

## 評分標準

- 期末專題（70%）
- 平時（30%）

## AI 協作政策

鼓勵使用 ChatGPT / Claude / Gemini 等工具協助學習與開發；作業與專題需附 AI 使用說明，且**報告時要能解釋每一行程式**。

## 授課教師

changytu @ o365.fcu.edu.tw
