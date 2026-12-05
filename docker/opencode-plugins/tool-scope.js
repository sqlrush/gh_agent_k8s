// 文件工具的匹配值在 1.18.27 各不相同。这里在实际执行入口检查目标，主代理和子代理共用。
import { execFileSync } from "node:child_process"
import { resolve } from "node:path"

const GUARD = "/opt/agent/toolscope.py"
const PYTHON = "/usr/local/bin/python3"
const BRANCH_MS = 25_000
const DEFAULT_MAX_STEPS = 3
const READ = new Set(["read", "glob", "grep", "list", "ls"])
const WRITE = new Set(["write", "edit", "multiedit"])

function checkedPath(directory, value, mode) {
  try {
    return execFileSync(PYTHON, ["-I", GUARD, "path", directory, mode, value],
      { encoding: "utf8", stdio: ["ignore", "pipe", "ignore"], timeout: 3000 }).trimEnd()
  } catch {
    throw new Error("工具权限拒绝：路径超出已授权目录。")
  }
}

export const GsdbToolScope = async ({ client, directory }) => {
  const timers = new Map()
  const configured = Number(process.env.GSDB_BRANCH_TIMEOUT_SECONDS)
  const limit = configured > 0 ? Math.min(BRANCH_MS, configured * 1000) : BRANCH_MS
  const cfgSteps = Number(process.env.GSDB_BRANCH_MAX_STEPS)
  const maxSteps = Number.isInteger(cfgSteps) && cfgSteps > 0 ? cfgSteps : DEFAULT_MAX_STEPS

  function clear(id) {
    clearTimeout(timers.get(id)?.timer)
    timers.delete(id)
  }

  function start(id, created) {
    if (timers.has(id)) return
    if (!Number.isFinite(created)) throw new Error("子会话缺少创建时间")
    const until = Math.min(Date.now(), created) + limit
    const branch = { until, steps: 0, timer: undefined }
    async function abort() {
      try {
        const result = await client.session.abort({ path: { id }, query: { directory } })
        if (result.error || result.data !== true) throw new Error()
      } catch {
        if (timers.get(id) === branch) branch.timer = setTimeout(abort, 250)
      }
    }
    timers.set(id, branch)
    branch.timer = setTimeout(abort, Math.max(0, until - Date.now()))
  }

  return {
    event: async ({ event }) => {
      const p = event.properties
      if (event.type === "session.created" && p.info.parentID && p.info.agent === "gsdb-worker") {
        start(p.info.id, p.info.time.created)
      }
      if (event.type === "session.idle") clear(p.sessionID)
      if (event.type === "session.deleted") clear(p.info.id)
    },
    "chat.message": async ({ agent, sessionID }) => {
      if (agent !== "gsdb-worker") return
      if (!timers.has(sessionID)) {
        // 续用 task_id 仍以原会话创建时间计时。
        const result = await client.session.get({ path: { id: sessionID }, query: { directory } })
        start(sessionID, result.data?.time?.created)
      }
      if (Date.now() >= timers.get(sessionID).until) throw new Error("该分支已到查证截止时间")
    },
    "tool.execute.before": async ({ tool, sessionID }, { args }) => {
      const branch = timers.get(sessionID)
      if (branch) {
        if (Date.now() >= branch.until) throw new Error("该分支已到查证截止时间")
        if (tool !== "skill") {
          if (branch.steps >= maxSteps) throw new Error("该分支已达工具调用步数上限")
          branch.steps += 1
        }
      }
      if (tool === "bash" || tool === "shell") {
        const workdir = checkedPath(directory, args.workdir || directory, "read")
        // opencode 保留模型提交的命令；配置中的受信 shell 会在执行时再次校验并展开参数。
        try {
          execFileSync(PYTHON, ["-I", GUARD, "check", workdir],
            { input: args.command, stdio: ["pipe", "ignore", "ignore"], timeout: 3000 })
        } catch {
          throw new Error("工具权限拒绝：请使用已授权目录和只读技能入口。")
        }
        args.workdir = workdir
        if (branch) args.timeout = Math.max(1, Math.min(args.timeout || limit, branch.until - Date.now()))
        return
      }
      if (tool === "apply_patch") throw new Error("请使用受目录权限约束的编辑工具")
      if (READ.has(tool) || WRITE.has(tool)) {
        const key = READ.has(tool) && tool !== "read" ? "path" : "filePath"
        args[key] = checkedPath(directory, resolve(directory, args[key] || "."), WRITE.has(tool) ? "write" : "read")
      }
    },
  }
}
