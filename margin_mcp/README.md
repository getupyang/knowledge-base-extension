# Margin 只读 MCP

用 Codex 或支持 MCP 的客户端查找曾经读过的文章、划线和完整问答。也可以按时间枚举一组记录，再由客户端分析。服务独立于 Chrome 和 Agent API，直接以只读方式打开当前安装的 comments.db，不调用生成模型。

## 安装和连接

使用 Python 3.11 或更新版本，在仓库根目录执行以下命令。环境、模型、向量缓存都放在仓库外。

```sh
python3 -m venv "$HOME/.margin-mcp-env"
PY="$HOME/.margin-mcp-env/bin/python"
"$PY" -m pip install -r margin_mcp/requirements.txt
DATA="${KB_DATA_DIR:-$HOME/.knowledge-base-extension}"
codex mcp add margin -- "$PY" -B "$PWD/margin_mcp/start.py" --data-dir "$DATA"
```

确认 DATA 指向正在使用的 Margin 数据目录。新建会话后可说「用 Margin 找到我上次讨论留存的那段问答，引用原话继续分析」。用 `codex mcp remove margin` 解除注册。移动仓库后需更新启动路径。

已经安装本机 Grok Build 时，也可用同一进程接入。用 `grok mcp doctor margin` 检查连接。

```sh
grok mcp add margin -- "$PY" -B "$PWD/margin_mcp/start.py" --data-dir "$DATA"
```

### 可选本机混合检索

安装 semantic-requirements.txt 中的依赖。准备 [Xenova/bge-small-zh-v1.5](https://huggingface.co/Xenova/bge-small-zh-v1.5) 的 tokenizer.json 和 onnx/model_quantized.onnx，将两者放在同一个模型目录下。设置 MODEL 指向该目录。注册时在启动参数末尾加 `--model "$MODEL"`。首次建索引可能较慢，可提前执行：

```sh
"$PY" -m pip install -r margin_mcp/semantic-requirements.txt
"$PY" -m margin_mcp --prepare --data-dir "$DATA" --model "$MODEL"
```

检索将中文字对、英文词、精确短语与本地向量结果合并，索引单条发言和相邻问答。向量缓存默认在 ~/.cache/margin-mcp，可用 --cache-dir 更改。缓存包含内容指纹和向量，属于个人数据。新内容在下次检索时增量编码。未配置模型时只按词检索。候选排名不等于确定匹配。中文小模型的跨语言能力、阈值与大库性能仍需评估。

### HTTP

设置随机环境变量 MARGIN_MCP_TOKEN（至少 24 字符），给同一启动命令增加 --http。服务只监听 127.0.0.1:8770/mcp，使用 Streamable HTTP 和 Authorization Bearer。不要将本地 Agent API 暴露到公网。远程客户端需要另配可达的 HTTPS 入口和兼容的鉴权。这里不含 OAuth、公共分享页、后台托管或跨设备同步。进程退出或电脑休眠时不可用。

## 用法

- recall 用描述查找，intent=locate，hint 可选 article 或 discussion。先看候选中的原话和说话人。线索不足时请用户补充。只查本人时指定 speaker=user。
- browse 不需要主题。按时间、活动或文章枚举，返回整组 set_id、命中计数、分页清单。since 含起点，until 不含终点。使用带时区的 ISO 时间。after_ai 表示同串已有 AI 发言，不能证明因果。
- read 的 refs 支持原网页 URL、库内 ID、margin: 加 ID、集合 ID。thread 读完整讨论，passage 以原句定位，text 读保存正文，bundle 取整页材料。material=raw 保留原话，summary 取已有文章摘要或有证据关联的思考总结，缺失时明确标记。两者可分开调用。画像、规则、信号、记忆问答等可经 recall 查找，再按 ID 读取。evidence 可展开已记录的依据。
- search 和 fetch 供基础检索客户端使用。搜索命中片段附原记录 ID 与偏移。外部 URL 指向文章来源，未必定位到私人评论。需要批量通读或追问上下文请使用 read。
- 有 next 就保持其他参数不变，传 cursor 继续。长文本用相同 ID 和字符 offset 拼接。预算是估计值，单条元信息可能超出。源版本变化时重取集合。不要将翻页结束说成网页抓取完整。context_only 标记范围外的补充材料。

仅覆盖当前库已保存的内容。浏览器未同步材料、缺失正文和合并过的接触事件无法复原。库内 ID 不保证跨库迁移后不变，margin: 引用供工具解析，不是公开网页。服务在内存中建立当前库的只读视图，适合单用户。不会主动写回、刷新总结或访问原文网站。

## 合成数据验收

```sh
"$PY" -m unittest margin_mcp.test_service
"$PY" -m margin_mcp.test_service
"$PY" -m margin_mcp.demo --model "$MODEL" --report /tmp/margin-demo.json
```

第二条命令临时监听回环端口。第三条启动独立 stdio 服务，先测关键词，再测混合检索，比较原始材料和已有摘要。省略 --model 则只测关键词。脚本按预设问题调用工具，不衡量客户端模型自主选择工具的成功率。
