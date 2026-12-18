# 钉钉机器人群发软件

钉钉群发面板 · 使用说明
========================================

<img width="1022" height="832" alt="image" src="https://github.com/user-attachments/assets/3ab5b843-1b69-4757-8bdd-e9d19676199a" />
<img width="778" height="591" alt="image" src="https://github.com/user-attachments/assets/103aa580-cf9f-42c0-b3a9-044ae1c7b2d7" />


一、启动
  双击「钉钉群发面板.exe」即可，无需安装 Python。

二、第一次使用
  1. 程序会自动在同目录生成 robots.json（如果还没有）。
  2. 点右上角「管理机器人（改 API / 描述）」：
       - 选中机器人 → 填 access_token、secret（SEC 开头）
       - 描述随便写，只用于面板显示，不会发到群里
       - 勾选「启用这个群」
       - 点「测试这条配置」，群里收到测试消息就说明配置对了
       - 点「保存并应用」，写入 robots.json 并立即生效

  也可以直接用记事本编辑 robots.json（保存为 UTF-8）。

三、发消息
  1. 左侧勾选要发的群
  2. 右侧输入内容（文本 / Markdown 可切换）
  3. 选「立即开始」或「定时开始」+ 开始时间
  4. 设置「共发送 N 次」和「间隔」（N=1 就是只发一次）
  5. 点「开始发送」

  点「预览发送内容」可以先看真正发出去的 JSON，
  确认内容就是原文，不会附加任何前缀。

四、注意事项
  * robots.json 必须和 exe 放在同一个文件夹，否则读不到配置。
  * 定时发送期间不要关闭程序，否则任务会中断。
  * 钉钉限制每个机器人每分钟最多 20 条，间隔建议 ≥ 3 秒。
  * robots.json 里是明文 token 和密钥，别随意外发或提交到代码仓库。
  * 单文件 exe 启动时会被解压到临时目录，首次启动慢 1~2 秒属正常。
  * 部分杀毒软件可能对 PyInstaller 打包的 exe 误报，添加信任即可。

五、文件说明
  钉钉群发面板.exe   主程序（图形界面）
  robots.json        机器人配置（token / 密钥 / 描述）
  panel_state.json   草稿（自动生成，存上次输入的内容）
  使用说明.txt       本文件
