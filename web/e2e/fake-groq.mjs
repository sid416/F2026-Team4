// A stand-in for Groq's API, so the end-to-end tests use the app's real Groq code without the
// network or a key. It answers with the tool call a model would choose for a few fixed messages.
import { createServer } from "node:http";

const PORT = 8011;

// The dates and stops the API offers come from the request, as they do for a real model.
function choose({ message, earlier = "", days }) {
  const day = days.find((d) => message.toLowerCase().includes(`day ${d.day}`));
  if (day && /tiring/i.test(message)) return ["lighten_day", { date: day.date }];
  const stop = days.flatMap((d) => d.stops).find((s) => message.includes(s.name));
  if (stop && /^remove/i.test(message)) return ["remove_stop", { place_id: stop.place_id }];
  if (/less walking/i.test(earlier + message)) {
    const minutes = message.match(/\d+/);
    return minutes ? ["change_setting", { name: "max_walk_minutes", value: minutes[0] }] : ["ask", { topic: "value" }];
  }
  return null;
}

createServer((req, res) => {
  let body = "";
  req.on("data", (chunk) => (body += chunk));
  req.on("end", () => {
    res.setHeader("Content-Type", "application/json");
    if (req.method !== "POST") return res.end("{}"); // Playwright checks that it is up
    const call = choose(JSON.parse(JSON.parse(body).messages.at(-1).content));
    const message = call
      ? { tool_calls: [{ function: { name: call[0], arguments: JSON.stringify(call[1]) } }] }
      : { content: "Sure, I did something!" }; // must never reach the traveler
    res.end(JSON.stringify({ choices: [{ message }] }));
  });
}).listen(PORT, "127.0.0.1");
