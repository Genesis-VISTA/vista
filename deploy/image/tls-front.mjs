#!/usr/bin/env node
// The server image's one port beyond loopback (holly-deployment design D1): TLS
// on VISTA_TLS_PORT (8443), piped to the UI on loopback. Obsidian's gateway is
// the client in production; before its route is live, the upstream is the
// development sign-in and the client an SSH tunnel.
//
// Nothing here checks who is calling: every API request needs a token the backend
// verifies itself, so this only adds TLS. Requests and responses stream through
// unbuffered (server-sent events), and an Upgrade (a websocket) becomes a raw
// tunnel. The entrypoint starts it and makes its certificate.
//
//   VISTA_TLS_PORT      port to listen on (8443)
//   VISTA_TLS_HOST      address to listen on (0.0.0.0)
//   VISTA_TLS_CERT      PEM certificate file
//   VISTA_TLS_KEY       PEM private key file
//   VISTA_TLS_UPSTREAM  what it fronts (http://127.0.0.1:3000)

import fs from "node:fs";
import http from "node:http";
import https from "node:https";
import net from "node:net";
import { pathToFileURL } from "node:url";

// Hop-by-hop headers: meaningful for one connection only, never passed on.
const HOP_BY_HOP = new Set([
  "connection", "keep-alive", "proxy-connection", "proxy-authenticate",
  "proxy-authorization", "te", "trailer", "transfer-encoding", "upgrade",
]);

function forwardedFor(req) {
  const prior = req.headers["x-forwarded-for"];
  const peer = req.socket.remoteAddress ?? "";
  return prior ? `${prior}, ${peer}` : peer;
}

function upstreamHeaders(req) {
  const headers = {};
  for (const [name, value] of Object.entries(req.headers)) {
    if (!HOP_BY_HOP.has(name)) headers[name] = value;
  }
  headers["x-forwarded-proto"] = "https";
  headers["x-forwarded-for"] = forwardedFor(req);
  return headers;
}

/**
 * A TLS server that pipes every request to `upstream` (an http:// URL).
 * Call `.listen()` on it.
 */
export function createTlsFront({ cert, key, upstream }) {
  const target = new URL(upstream);
  const host = target.hostname;
  const port = Number(target.port || 80);

  const server = https.createServer(
    {
      cert,
      key,
      // A slow upload (a knowledge base's PDFs) may take longer than Node's
      // default 300 s to arrive; the headers still have to come within a minute.
      requestTimeout: 0,
      headersTimeout: 60_000,
    },
    (req, res) => {
      const out = http.request(
        { host, port, method: req.method, path: req.url, headers: upstreamHeaders(req) },
        (answer) => {
          const headers = {};
          for (const [name, value] of Object.entries(answer.headers)) {
            if (!HOP_BY_HOP.has(name)) headers[name] = value;
          }
          res.writeHead(answer.statusCode ?? 502, answer.statusMessage, headers);
          // Each chunk goes out as it arrives: nothing waits for a full response.
          res.flushHeaders();
          answer.pipe(res);
        },
      );
      out.on("error", (error) => {
        if (!res.headersSent) {
          res.writeHead(502, { "content-type": "text/plain; charset=utf-8" });
          res.end(`VISTA's UI at ${upstream} is not answering: ${error.message}\n`);
        } else {
          res.destroy(error);
        }
      });
      // The browser gone: stop the request upstream too.
      res.on("close", () => out.destroy());
      req.pipe(out);
    },
  );

  // A websocket: send the handshake on as written, then tunnel bytes both ways.
  server.on("upgrade", (req, socket, head) => {
    const up = net.connect(port, host, () => {
      const lines = [`${req.method} ${req.url} HTTP/${req.httpVersion}`];
      for (let i = 0; i < req.rawHeaders.length; i += 2) {
        const name = req.rawHeaders[i].toLowerCase();
        if (name === "x-forwarded-proto" || name === "x-forwarded-for") continue;
        lines.push(`${req.rawHeaders[i]}: ${req.rawHeaders[i + 1]}`);
      }
      lines.push("X-Forwarded-Proto: https", `X-Forwarded-For: ${forwardedFor(req)}`);
      up.write(`${lines.join("\r\n")}\r\n\r\n`);
      if (head.length) up.write(head);
      up.pipe(socket);
      socket.pipe(up);
    });
    const close = () => {
      up.destroy();
      socket.destroy();
    };
    up.on("error", close);
    socket.on("error", close);
    up.on("close", close);
    socket.on("close", close);
  });

  return server;
}

function main() {
  const port = Number(process.env.VISTA_TLS_PORT || 8443);
  const host = process.env.VISTA_TLS_HOST || "0.0.0.0";
  const upstream = process.env.VISTA_TLS_UPSTREAM || "http://127.0.0.1:3000";
  const certFile = process.env.VISTA_TLS_CERT;
  const keyFile = process.env.VISTA_TLS_KEY;
  if (!certFile || !keyFile) {
    console.error("tls-front: set VISTA_TLS_CERT and VISTA_TLS_KEY");
    process.exit(2);
  }
  const server = createTlsFront({
    cert: fs.readFileSync(certFile),
    key: fs.readFileSync(keyFile),
    upstream,
  });
  server.listen(port, host, () => {
    console.log(`tls-front: https://${host}:${port} -> ${upstream}`);
  });
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  main();
}
