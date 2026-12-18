#!/usr/bin/env node
// PGlite host for wardrobe-intelligence.
//
// Starts one PGlite instance (in memory or on disk) behind a PostgreSQL
// wire-protocol TCP server bound to 127.0.0.1, so ordinary PostgreSQL clients
// (psycopg, DBeaver, DataGrip, ...) can connect to it.
//
// Protocol with the Python manager (wardrobe_intel/storage/pglite.py):
//   * exactly one JSON line is printed on stdout once the server listens:
//         {"event":"ready","port":54321,"version":"PostgreSQL ..."}
//   * the process exits 0 after closing the database when its stdin is closed,
//     or when it receives SIGTERM / SIGINT.
//
// Usage: node host.mjs [--data-dir <dir>] [--port <n>] [--max-connections <n>]
//   --data-dir          directory for the on-disk database; omit for in-memory
//   --port              TCP port, 0 = let the OS choose (default 0)
//   --max-connections   concurrent client connections (default 4); PGlite is a
//                       single-connection database, queries are serialised
import { PGlite } from '@electric-sql/pglite'
import { PGLiteSocketServer } from '@electric-sql/pglite-socket'

function arg(name, fallback) {
  const index = process.argv.indexOf(name)
  return index === -1 ? fallback : process.argv[index + 1]
}

const dataDir = arg('--data-dir', null)
const port = Number(arg('--port', '0'))
const maxConnections = Number(arg('--max-connections', '4'))

if (!Number.isInteger(port) || port < 0 || port > 65535) {
  console.error(`invalid --port: ${process.argv.join(' ')}`)
  process.exit(2)
}

const db = dataDir ? await PGlite.create(dataDir) : await PGlite.create()
const server = new PGLiteSocketServer({ db, host: '127.0.0.1', port, maxConnections })

let stopping = false
async function shutdown(reason) {
  if (stopping) return
  stopping = true
  try {
    await server.stop()
  } catch {
    // the server may already be closed
  }
  try {
    await db.close()
  } catch {
    // closing must never keep the process alive
  }
  console.log(JSON.stringify({ event: 'stopped', reason }))
  process.exit(0)
}

process.stdin.on('end', () => shutdown('stdin-closed'))
process.on('SIGTERM', () => shutdown('SIGTERM'))
process.on('SIGINT', () => shutdown('SIGINT'))

try {
  await server.start()
  const {
    rows: [{ version }],
  } = await db.query('select version()')
  const address = server.getServerConn()
  console.log(
    JSON.stringify({
      event: 'ready',
      port: Number(address.slice(address.lastIndexOf(':') + 1)),
      version,
    }),
  )
} catch (error) {
  console.log(JSON.stringify({ event: 'error', message: String(error?.message ?? error) }))
  process.exit(1)
}

// Keep the event loop alive until stdin closes.
process.stdin.resume()
