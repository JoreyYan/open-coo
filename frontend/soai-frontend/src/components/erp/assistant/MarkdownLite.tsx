'use client'

/**
 * soai 助手回复用的轻量 markdown 渲染。
 *
 * 为什么不用 `prose`:仓库里没装 @tailwindcss/typography,`prose` 是一组死类,
 * 写了也不生效(NewMainLayout 里那串 prose-p:my-2 同样没效果)。
 * 所以这里逐标签给类,和 NewMainLayout 里那套保持一致 —— 不引新依赖。
 */
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'

export default function MarkdownLite({ text }: { text: string }) {
  return (
    <ReactMarkdown
      remarkPlugins={[remarkGfm]}
      components={{
        h1: ({ node, ...p }) => <h1 className="text-base font-bold mt-2 mb-1" {...p} />,
        h2: ({ node, ...p }) => <h2 className="text-sm font-bold mt-2 mb-1" {...p} />,
        h3: ({ node, ...p }) => <h3 className="text-sm font-semibold mt-1 mb-1" {...p} />,
        p: ({ node, ...p }) => <p className="my-1 leading-relaxed" {...p} />,
        ul: ({ node, ...p }) => <ul className="list-disc ml-4 my-1" {...p} />,
        ol: ({ node, ...p }) => <ol className="list-decimal ml-4 my-1" {...p} />,
        li: ({ node, ...p }) => <li className="my-0.5" {...p} />,
        a: ({ node, ...p }) => <a className="text-blue-600 underline" target="_blank" rel="noreferrer" {...p} />,
        blockquote: ({ node, ...p }) => (
          <blockquote className="border-l-2 border-slate-300 pl-2 text-slate-600 my-1" {...p} />
        ),
        table: ({ node, ...p }) => (
          <div className="overflow-x-auto my-2">
            <table className="text-xs border-collapse" {...p} />
          </div>
        ),
        th: ({ node, ...p }) => <th className="border border-slate-300 px-2 py-1 bg-slate-100 text-left" {...p} />,
        td: ({ node, ...p }) => <td className="border border-slate-300 px-2 py-1" {...p} />,
        code: ({ node, className, children, ...rest }: any) => {
          // 行内 code 没有 language-xxx 类,块级由 pre 包着 —— 用有没有换行来分辨更稳。
          const block = String(children ?? '').includes('\n')
          return block ? (
            <code className="block bg-slate-100 p-2 rounded my-2 text-xs font-mono overflow-x-auto whitespace-pre" {...rest}>
              {children}
            </code>
          ) : (
            <code className="bg-slate-100 px-1 py-0.5 rounded text-xs font-mono" {...rest}>
              {children}
            </code>
          )
        },
        pre: ({ node, ...p }) => <pre className="my-1" {...p} />,
        strong: ({ node, ...p }) => <strong className="font-semibold" {...p} />,
      }}
    >
      {text}
    </ReactMarkdown>
  )
}
