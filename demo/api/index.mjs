// Vercel 入口:把演示后端部署成一个函数(vercel.json 把所有路径都转到这里)。
// 本机运行不用它,直接 node demo/server.mjs。
import { handle } from '../server.mjs'

export default function handler(req, res) {
  return handle(req, res)
}
