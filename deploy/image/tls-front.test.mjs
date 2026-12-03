// Test of tls-front.mjs: a streamed response (server-sent events) arrives as it
// is written, the gateway's token header and the forwarding headers reach the
// upstream, a websocket is tunnelled both ways, and a UI that is down is a 502.
//
//   node --test deploy/image/
//
// Needs openssl, to make a throwaway certificate.

import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import crypto from "node:crypto";
import fs from "node:fs";
import http from "node:http";
import https from "node:https";
import net from "node:net";
import os from "node:os";
import path from "node:path";
import { after, before, test } from "node:test";
import tls from "node:tls";

import { createTlsFront } from "./tls-front.mjs";

const WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11";

let dir, upstream, front, frontPort;

function listen(server) {
  return new Promise((resolve) => server.listen(0, "127.0.0.1", () => resolve(server.address().port)));
}

before(async () => {
  dir = fs.mkdtempSync(path.join(os.tmpdir(), "tls-front-"));
  execFileSync(
    "openssl",
    ["req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes",
      "-days", "1", "-subj", "/CN=localhost",
      "-keyout", path.join(dir, "key.pem"), "-out", path.join(dir, "cert.pem")],
    { stdio: "ignore" },
  );

  upstream = http.createServer((req, res) => {
    if (req.url === "/events") {
      res.writeHead(200, { "content-type": "text/event-stream", "cache-control": "no-store" });
      res.write("data: one\n\n");
      setTimeout(() => res.end("data: two\n\n"), 600);
      return;
    }
    res.writeHead(200, { "content-type": "application/json" });
    res.end(JSON.stringify({ url: req.url, headers: req.headers }));
  });
  // A websocket echo: the handshake, then every byte sent back.
  upstream.on("upgrade", (req, socket) => {
    const accept = crypto.createHash("sha1").update(req.headers["sec-websocket-key"] + WS_GUID).digest("base64");
    socket.write(
      "HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n" +
        `Sec-WebSocket-Accept: ${accept}\r\nX-Seen-Proto: ${req.headers["x-forwarded-proto"]}\r\n\r\n`,
    );
    socket.pipe(socket);
  });
  const upstreamPort = await listen(upstream);

  front = createTlsFront({
    cert: fs.readFileSync(path.join(dir, "cert.pem")),
    key: fs.readFileSync(path.join(dir, "key.pem")),
    upstream: `http://127.0.0.1:${upstreamPort}`,
  });
  frontPort = await listen(front);
});

after(() => {
  front?.close();
  upstream?.close();
  fs.rmSync(dir, { recursive: true, force: true });
});

function get(pathname, headers = {}, port = frontPort) {
  return new Promise((resolve, reject) => {
    const req = https.get({ host: "127.0.0.1", port, path: pathname, headers, rejectUnauthorized: false }, resolve);
    req.on("error", reject);
  });
}

async function body(res) {
  let text = "";
  for await (const chunk of res) text += chunk;
  return text;
}

test("a server-sent event arrives before the stream ends", async () => {
  const started = Date.now();
  const res = await get("/events");
  assert.equal(res.statusCode, 200);
  assert.equal(res.headers["content-type"], "text/event-stream");
  const first = await new Promise((resolve) => res.once("data", resolve));
  assert.equal(first.toString(), "data: one\n\n");
  assert.ok(Date.now() - started < 450, `the first event took ${Date.now() - started} ms`);
  assert.equal(await body(res), "data: two\n\n");
});

test("the gateway's token and the forwarding headers reach the upstream", async () => {
  const res = await get("/api/projects?x=1", { "x-access-token": "token-from-the-gateway", connection: "keep-alive" });
  const seen = JSON.parse(await body(res));
  assert.equal(seen.url, "/api/projects?x=1");
  assert.equal(seen.headers["x-access-token"], "token-from-the-gateway");
  assert.equal(seen.headers["x-forwarded-proto"], "https");
  assert.equal(seen.headers["x-forwarded-for"], "127.0.0.1");
});

test("a websocket is tunnelled both ways", async () => {
  const socket = tls.connect({ host: "127.0.0.1", port: frontPort, rejectUnauthorized: false });
  await new Promise((resolve) => socket.once("secureConnect", resolve));
  socket.write(
    "GET /socket HTTP/1.1\r\nHost: localhost\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n" +
      `Sec-WebSocket-Key: ${crypto.randomBytes(16).toString("base64")}\r\nSec-WebSocket-Version: 13\r\n\r\n`,
  );
  let received = "";
  const until = (text) =>
    new Promise((resolve) => {
      const check = () => {
        if (received.includes(text)) {
          socket.off("data", onData);
          resolve();
        }
      };
      const onData = (chunk) => {
        received += chunk;
        check();
      };
      socket.on("data", onData);
      check();
    });
  await until("\r\n\r\n");
  assert.match(received, /^HTTP\/1\.1 101 /);
  assert.match(received, /X-Seen-Proto: https/);
  socket.write("ping across the tunnel");
  await until("ping across the tunnel");
  socket.destroy();
});

test("a UI that is down is a 502 that says so", async () => {
  const closed = net.createServer();
  const deadPort = await listen(closed);
  await new Promise((resolve) => closed.close(resolve));
  const dead = createTlsFront({
    cert: fs.readFileSync(path.join(dir, "cert.pem")),
    key: fs.readFileSync(path.join(dir, "key.pem")),
    upstream: `http://127.0.0.1:${deadPort}`,
  });
  const port = await listen(dead);
  try {
    const res = await get("/", {}, port);
    assert.equal(res.statusCode, 502);
    assert.match(await body(res), /not answering/);
  } finally {
    dead.close();
  }
});
