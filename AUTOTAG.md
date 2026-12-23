# 签屿 NAS 自动贴标

在能读写资料库副本的机器上运行，Python 3.9 以上，无需 Qt。建议每个库只指定一个运行实例。只读原文件，把标签关联追加到资料库的 `.qianyu/sync`。首次执行会处理已有文件。默认不开启联网模型。

## 在临时测试库试用

解压后在工具目录执行以下命令。测试文件和私有工作区在新建的临时目录里。

```sh
demo=$(mktemp -d)
mkdir -p "$demo/库/项目甲/会议" "$demo/配置"
cp examples/folder-plan.json "$demo/配置/plan.json"
cp examples/settings.json "$demo/配置/settings.json"
touch "$demo/库/项目甲/会议/2026-12-23 周会.pdf"
python3 autotag.py "$demo/库" "$demo/配置" preview --report "$demo/配置/试跑.csv"
python3 autotag.py "$demo/库" "$demo/配置" run
python3 autotag.py "$demo/库" "$demo/配置" run
```

试跑预计新增 3 条关联，第一次 run 新增 3 条，第二次为 0。测试不需要真实资料库或密码。运行 `python3 -m unittest test_autotag` 可验证模拟模型、断网降级、定时循环和桌面端同步。

## 先试跑，再审核

preview 只读打开已有状态库，按需查询历史关联，新发现的增量只在临时表中核对。不建立同步目录或持久状态库，不读文件正文，不调用模型。would_add 只统计本轮预计追加的规则及日期关联，已处理文件计入 unchanged。remaining 表示超过本轮上限的待处理文件数。needs_ai 统计还需模型判断的文件数，实际模型返回项可能改变最终数量。文件或同步记录在试跑后仍会变化。

不带 --report 时输出 JSON 明细。加 --report 可导出带中文表头的 CSV，包含相对路径、标签、命中依据和试跑结果。list 也可导出待审核编号、路径、标签和模型分数。请把两种报告保存在资料库外，选择新文件名。报告是明文快照，编辑 CSV 不会写入签屿。实际审核仍使用 approve 和 reject。

## 配置与运行

- plan.json 使用 [Codex 清单规范](CODEX-IMPORT.md)，包含标签字典、目录规则和指定文件。目录逐级叠加，允许暂时为空。可先用 prepare_import.py 校验具体路径。无需另行导入 import.json。
- settings.json 的 keywords 是标签名到文件名关键词数组的映射，命中任一关键词即可。不读取桌面端私有目录规则。dates 默认识别文件名中的完整日期，如 20261223、2026年12月23日、2026-12-23。日期归入「时间」，不会用修改时间补全日期。
- 目录、指定文件、关键词命中时跳过 AI。否则可由模型从清单中选择项目、单位、主题、文种等标签，清单最多 80 个候选。默认不发送正文。将 settings.json 中 ai 的 null 替换为下面的对象即可启用模型。

```json
{"base":"https://gateway.example/v1","model":"模型名称","send_text":false}
```

用运行环境的密钥管理功能注入 QIANYU_API_KEY。密钥不要写进配置和同步目录。模型会收到文件名和可选标签名。send_text 为 true 时还会发送支持文档的前 2400 字，PDF 需要 pdftotext。只使用可信网关。模型自报分数不代表准确率，默认分数达到 0.9 自动添加，低于阈值进入本机审核。模型返回的字典外标签不采用。

在上面的测试终端中可使用以下命令，实际编号以 list 输出为准。

```sh
python3 autotag.py "$demo/库" "$demo/配置" list
python3 autotag.py "$demo/库" "$demo/配置" list --report "$demo/配置/待审核.csv"
python3 autotag.py "$demo/库" "$demo/配置" approve 1 2
python3 autotag.py "$demo/库" "$demo/配置" reject 3
python3 autotag.py "$demo/库" "$demo/配置" watch --minutes 30
```

watch 立即运行一次，每轮结束后等待指定分钟数。Ctrl+C 停止。也可由 NAS 计划任务周期执行 run，使用绝对路径，二选一。每轮遍历文件元数据，按文件标识、大小、修改时间和配置跳过已处理项，limit 默认 200。模型请求失败会在下次扫描重试，单轮 3 次错误后暂缓联网，规则继续执行。配置或文件变化后会重新评估，旧审核编号失效。审核命令与扫描共用写锁，忙时请稍后重试。

## 同步范围

私有工作区须在资料库外并限制访问。state.sqlite3 保存文件签名、同步记录索引和待确认项。不要将它同步到其他设备。工具只追加普通标签关联，移出目录或停用规则不会撤销贴标。已有同名标签沿用原定义，已在同步记录中删除的关联不会重新添加。不能感知尚未上传的手动修改，先完成设备同步。

只适用于新式 .qianyu/sync 布局。应使用正常同步的本地副本或受支持的挂载，禁止直接改写 Nextcloud 服务端内部数据目录。确保客户端包含隐藏同步目录，且电脑、手机指向同一资料库。工具本身不上传原文件，不操作 Nextcloud 原生系统标签。若同步历史缺失，先检查挂载及原同步目录。
