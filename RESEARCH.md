# TagLyst Next 对照研究与验证记录

## 目标与证据边界

目标是弄清官方如何组织资料、如何把现有标签带到 UOS，以及哪些操作能由独立的本地应用提供。没有执行原版 Windows 安装器，没有分析授权机制，没有复制原版代码、图标或示例文档进发布包。

1. 官网 `https://www.taglyst.com/` 的功能介绍列出多库、标签分组与颜色、同义词、按目录或类型或时间查找、预览、备注和导出，并说明使用文件名标签。它是产品说明，不证明具体实现。下载页 `https://www.taglyst.com/download-next` 指向 Windows 4.752 和 macOS 4.579。本次只研究 Windows 样本，不对其他发行渠道下结论。
2. REA CLI 6.8.0 `inspect-artifact`：官网下载的 `tagLyst.Next.setup.4752.exe` 为 PE，90,467,520 字节，SHA-256 `7cf04661d8be63ef1c31282792c82878b697d5dabeef90965b4ace2eecb58a58`。父证据 `ev_793725b551be0fe2878f75e7a0a6a4a938134404b7ce619aa8a00a85a847ade7`。只覆盖外层。
3. 普通工具 7-Zip 26.01 读取版本资源为 4.752.0.0。解包时报告 Headers Error 警告，指定 NSIS 后成功读取选定文件。获得 `run/resources/app.asar` 和演示库；未验证厂商数字签名。REA `analyze-javascript-application --source-path package.json` 生成静态清单证据 `ev_156c90075d700e956fc11c8f31e6443b02cd0e01a0e703b523d33d0c1ea2de98`，ASAR SHA-256 `b6fab4a920ac5a808238b51fa7f92d322c06c1e2b9103b70774d49717dc97e34`。单独解析包内 manifest 得到 name 为 tagLyst Next、main 为 main.js、version 为 3.1.0。因此外层发布版本和内部清单版本不混用。另 6896 项不在所选源码分析范围内，不从该结果推断运行时操作。
4. 普通工具读取 NSIS 演示文件名和 JSON：6 个带配置的示例库中 `$$TGL.taggingChar.json` 均为 `"#"`，文件名出现 `标题#甲#乙.ext`、`标题#$STARRED.ext`。`$$TGL.tagDB.json` 可见 `tagName`、`groupNameArray`、`textClass`、`tagAliasNameArray` 及 `_tagGroup:` 配置记录。组记录不是普通标签，未作为标签导入。样本显示一个标签可出现多个分组，签屿只保留第一个。星标映射和别名归并是依据样本做的兼容选择，并非已验证的原版完整语法。

## 本地验收

- 在 Debian 12 x86-64 上用 Python 3.11、PyQt5 5.15.11 的 offscreen 平台检查实际界面；系统不是 UOS。未验证 UOS 安装策略、国产 CPU 软件源、系统文件管理器及默认程序联动。
- 用 7 个演示目录（包括一个模板目录）在隔离数据库中扫描；排除内部元数据等后共 285 个文件，其中 250 个获得标签或星标，每库读到一个星标。再次导入后文件关联不变。这个计数验证样本兼容性，不代表与原版逐条核对的准确率。
- 临时文件检查：中文路径、跳过符号链接、数据库重开、多标签交并集、别名、改名关联、失联保留、CSV 导出与 JSON 合并。窗口检查：1024×650 下切换预览、DOCX 文本、Poppler PDF 首页、混合批量贴标、星标视图和备注搜索。
- 独立设计：直接读取选定目录，改用每库单独的本机 SQLite。明确导入后不写回文件名；搜索规则、存储方式、改名判断和界面均为本应用设计。尚未验证原版全部分隔符转义、特殊标签、备注存储或多端同步协议。
