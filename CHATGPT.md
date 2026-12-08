# 在 Margin 中使用 ChatGPT 订阅

适用于由本人控制、免费使用的本地开源安装。能否使用取决于 OpenAI 的账号、套餐、工作区和地区策略。官方示例列举了符合条件的 Plus 和 Pro 用户。请以授权页和实际调用为准。收费产品或托管服务需另行核实准入。[官方接入说明](https://developers.openai.com/siwc/token-sharing-open-source) · [使用条款](https://openai.com/policies/sign-in-with-chatgpt-terms/)

## macOS 安装

使用包含此功能的同一版本扩展和引擎。准备 Git、Python 3.11 或更新版本、Chrome 和可解锁的系统钥匙串。无需安装 Codex CLI 或填写 API Key。

1. 在仓库根目录运行 `bash install.sh`，它会安装依赖、启动本机服务并尝试配置登录自启。请先确认 8765、8766 端口可供 Margin 使用，启动脚本会停止占用它们的进程。已有安装请先备份配置并使用原数据目录。
2. 打开 `chrome://extensions`，开启开发者模式，加载包含 `manifest.json` 的仓库目录。已加载时点刷新，再刷新阅读中的网页。保留这个目录的位置，移动可能改变扩展 ID。
3. 打开 Margin，选择「ChatGPT 订阅」。已有 AI 服务时先点「切换」。点击 **Continue with ChatGPT**，在 OpenAI 页面选择自己的账号和工作区，并确认订阅使用权限。授权仅在当前电脑完成。请勿复制回调地址给他人。
4. **授权后还需启用订阅。** 从浏览器工具栏或拼图菜单重新打开 Margin，确认账号，从账号返回的列表选择模型。推理强度只显示服务声明的选项，默认交给模型。点击「保存并使用 ChatGPT 订阅」。首次连接需主动保存才能切换。若退出时仍选中订阅，重新授权后会沿用上次保存的模型，请检查它是否仍可用。
5. 在普通网页划线并评注，点击「请 AI 回复」，再试「继续追问」。完整回复出现才说明该请求实际可用。Margin 会等流完整结束后展示回复。

如果 Python 禁止全局安装包，或希望手动启动，可在**全新安装**中改用下列步骤代替第 1 步。已有配置请保留。每次手动启动前激活同一个虚拟环境。自动启动若使用了不同的 Python，也请改为手动启动。

```sh
python3 -m venv "$HOME/.margin-venv"
. "$HOME/.margin-venv/bin/activate"
python -m pip install -r requirements.txt
(umask 077; set -C; printf '%s\n' MEMAI_REQUIRE_TOKEN=on MEMAI_LLM_FALLBACK=fail > "$HOME/.kb_config")
bash start.sh
```

## 额度、数据和后台任务

- 一次提问可能分别请求意图判断和回答。手动记忆问答及手动整理画像、工作方式也可使用订阅。请求可能包含相关网页、划线、对话和本机记忆，按需使用网页搜索。此授权不会导入 ChatGPT 历史聊天。[隐私说明](PRIVACY.md)
- 在扩展的 AI 服务设置中点「查看用量与每周上限」，进入 [ChatGPT 用量页](https://chatgpt.com/settings/usage)。在应用列表找到 Margin，查看实际用量。支持的个人套餐可设置每周上限，工作区还受管理员策略影响。上限代表最多能用多少，实际消耗以官方页面为准。明确达到用量限制时，Margin 暂停订阅推理。额度恢复后，在账号设置点击继续使用。不会自动改用 API Key。切换其他服务需要你主动选择。
- 此版本不提供后台订阅授权。选中订阅时，Worker 暂停领取任务，Memory Growth、Dreaming 等不会使用订阅。批注、已有记忆读取和任务记录保留。切换其他服务后，积压任务可能使用该服务的额度。
- 当前每个本机安装保留一个注册。设置可重新授权或退出。退出会尝试撤销可续期会话，清除本机令牌，保留安装标识和账号映射。已提交的请求仍可能完成。远端撤销未确认时，去 ChatGPT 设置断开应用。退出不会删除批注，也不会自动选择其他服务。
- 多台电脑或独立数据目录可能分别注册为同名 Margin。退出会撤销本地使用的续期会话，但官方列表可能仍保留连接。应用旁的百分比是上限。要移除旧连接，请在 ChatGPT 设置的「安全与登录」中查看登录连接，确认对应安装后再断开。无法区分时请勿按列表顺序猜测。
- 凭据加密保存在本机数据目录的 `.margin-siwc`，密钥保存在系统钥匙串。请使用单人系统账号、可信扩展和本地阅读内容。可用 `MEMAI_ALLOWED_EXTENSION_IDS` 限制可配对的扩展。不要复制授权目录到另一台机器。

## 排障

- 若点击登录后提示缺少组件，请在启动引擎所用的 Python 环境、仓库根目录运行 `python3 -m pip install -r requirements.txt`，重启引擎后重试。仅能打开设置页并不能确认登录组件已安装。
- 页面关闭、拒绝或超过五分钟时，从扩展取消或重新发起。只使用最新页面。在本机浏览器完成回调，允许访问 127.0.0.1。
- 若提问提示尚未启用 AI 服务，打开扩展确认模型，点「保存并使用 ChatGPT 订阅」。看到已连接后回到原批注点「重新生成」，无需重复授权。
- 登录成功但未允许订阅时，点重新授权。模型或搜索被拒时刷新模型，检查账号与工作区权限。服务暂不可用时稍后重试。
- 引擎连接失败时确认扩展与引擎版本一致，重新启动并运行 `scripts/kb-health`。钥匙串不可用时检查系统登录状态及 Python 依赖。没有明文保存模式。
- 更换扩展目录后优先恢复原路径。若必须换账号或重建注册，先在 ChatGPT 设置断开旧授权，停止引擎，将数据目录下的 `.margin-siwc` 移至仅本人可读的私有备份目录，重启后重新登录。不要删除批注数据库。旧加密文件仍属敏感数据，应在确认恢复后安全清理。

## 调用方式

| 维度 | ChatGPT 订阅 | Codex CLI |
| --- | --- | --- |
| 授权 | Margin 独立 OAuth 注册、PKCE 和本机续期 | 由本机 CLI 管理 |
| 执行 | Python 直连公开 Responses API，逐条读取 SSE | 启动 Codex 子进程，解析 CLI 事件 |
| 模型与推理 | 当前账号模型目录及其声明的强度 | CLI 模型配置及 Margin 的 Codex 强度设置 |
| 工具 | Responses 支持的网页搜索，受账号策略限制 | CLI 工具、沙箱和搜索配置 |
| 对话和记忆 | Margin 组装当前请求，发送历史，关闭服务端响应存储 | Margin 组装提示，交给 CLI 执行 |

两条路径共享 Margin 的提示、上下文检索和本地记录。路由仍按现有策略执行，包括已有的 Codex 专属分支。比较结果时应分别记录实际模型、推理强度、授权、执行方式、路由、工具和上下文。订阅用量以 ChatGPT 为准。

协议参考包括 [Paste Perfect 示例](https://developers.openai.com/cookbook/articles/sign-in-with-chatgpt)、[模型和推理](https://developers.openai.com/siwc/token-sharing-open-source/models-and-inference)、[会话管理](https://developers.openai.com/siwc/token-sharing-open-source/profiles-and-sessions)及[错误恢复](https://developers.openai.com/siwc/token-sharing-open-source/errors-and-recovery)。
