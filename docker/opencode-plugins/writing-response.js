// 只处理已结束采证的写作请求。所有协议内容都当数据，绝不回放其中的工具。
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
        const headers = new Headers(response.headers)
        headers.delete("content-encoding")
        headers.delete("content-length")
        return new Response(raw, {status: response.status, headers})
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
