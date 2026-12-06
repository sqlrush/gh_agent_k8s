import { MISSING_MATERIAL } from "./diagnosis-submission.js"

// 写作请求中的协议标记都当数据，绝不回放其中的工具。
const TOOL_MARKER = /<\/?(?:[|｜]+\s*(?:DSML\b|tool[▁_]calls?[▁_])|(?:tool_calls?|function_calls?)(?=[\s>]))/iu
const UNAVAILABLE = "本轮未能生成可交付的诊断正文，请重新发送问题。"

function frames(raw, stream) {
  if (!stream) return [JSON.parse(raw)]
  const packets = []
  for (const block of raw.replace(/\r\n?/g, "\n").split("\n\n")) {
    const data = block.split("\n").filter(line => line.startsWith("data:"))
      .map(line => line.slice(5).replace(/^ /, "")).join("\n")
    if (data && data !== "[DONE]") packets.push(JSON.parse(data))
  }
  return packets
}

function inspect(raw, stream) {
  let text = "", finish, usage, invalid = false
  for (const packet of frames(raw, stream)) {
    usage = packet.usage || usage
    if (packet.error || !Array.isArray(packet.choices)) invalid = true
    for (const choice of packet.choices || []) {
      const part = stream ? choice.delta : choice.message
      if (!part || (choice.index ?? 0) !== 0 || part.tool_calls?.length || part.function_call) invalid = true
      if (part?.content != null && typeof part.content !== "string") invalid = true
      text += typeof part?.content === "string" ? part.content : ""
      if (choice.finish_reason != null) finish = choice.finish_reason
    }
  }
  return { valid: !invalid && finish === "stop" && Boolean(text.trim()) && !TOOL_MARKER.test(text), usage }
}

function nativeResponse(raw, response) {
  const headers = new Headers(response.headers)
  headers.delete("content-encoding")
  headers.delete("content-length")
  return new Response(raw, {status: response.status, headers})
}

// 还有定向查证或知识库取舍时，让模型选择工具。完整响应核对后才交给引擎，
// 这一步的普通 stop 正文不能替代本轮证据门。HTTP 失败沿用引擎的错误处理。
export async function awaitingSubmission(send, request, localReply, pending) {
  let usage
  const next = {...request, messages: [...request.messages, {role: "user", content:
    (pending.ledger ? "" : "先登录并用原问题运行首诊。") +
    "本轮还没有通过证据门。只发起必要的查证工具调用，查证齐备就提交本轮判断。"}]}
  for (let attempt = 0; attempt < 2; attempt++) {
    const response = await send(next)
    if (!response.ok) return response
    const raw = await response.text()
    let finish, packets, hasTool = false, visibleText = false, valid = true
    try {
      packets = frames(raw, request.stream)
      for (const packet of packets) {
        if (packet.error || !Array.isArray(packet.choices)) valid = false
        usage = packet.usage || usage
        for (const choice of packet.choices || []) {
          if ((choice.index ?? 0) !== 0) valid = false
          const message = request.stream ? choice.delta : choice.message
          if (message?.tool_calls?.some(call => call.function?.name)) hasTool = true
          if (message?.content) {
            visibleText = true
            message.content = null
          }
          if (choice.finish_reason != null) finish = choice.finish_reason
        }
      }
    } catch { valid = false }
    if (valid && finish === "tool_calls" && hasTool) {
      if (!visibleText) return nativeResponse(raw, response)
      const body = request.stream ? packets.map(p => "data: " + JSON.stringify(p) + "\n\n").join("") +
        "data: [DONE]\n\n" : JSON.stringify(packets[0])
      return nativeResponse(body, response)
    }
    if (Date.now() >= pending.deadline) break
    next.messages = [...next.messages, {role: "user", content: "刚才未收到工具调用。请发起实际工具调用以继续本次诊断。"}]
  }
  return localReply(MISSING_MATERIAL, request, usage)
}

// 原始正文可能跨多个 SSE 事件，连最后一个事件也可能是调用标记。
// 在交给引擎前核对整条回复，保留正常回复的原始事件、用量和结束原因。
export async function writingResponse(send, request, fallback, localReply, signal) {
  let usage
  let reason = "写作正文为空、未完成或含工具协议"
  try {
    const response = await send()
    if (response.ok) {
      const raw = await response.text()
      const result = inspect(raw, Boolean(request.stream))
      if (result.valid) {
        return nativeResponse(raw, response)
      }
      usage = result.usage
    } else {
      reason = "模型服务返回 HTTP " + response.status
      await response.body?.cancel()
    }
  } catch (error) {
    if (signal?.aborted || error?.name === "AbortError") throw error
    reason = "写作响应无法读取或解析"
  }
  if (signal?.aborted) throw signal.reason
  const answer = typeof fallback === "string" && fallback.trim() && !TOOL_MARKER.test(fallback) ? fallback : UNAVAILABLE
  console.warn("gsdb-diagnosis-writing " + reason)
  return localReply(answer, request, usage)
}
