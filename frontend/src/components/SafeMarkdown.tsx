import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";

const REMARK_PLUGINS = [remarkGfm];

// A model or release note may suggest a link, but must never initiate a
// request just by rendering. ReactMarkdown also filters unsafe URI schemes.
export default function SafeMarkdown({ children }: { children: string }) {
  return (
    <ReactMarkdown
      remarkPlugins={REMARK_PLUGINS}
      skipHtml
      disallowedElements={["img"]}
      components={{
        a: ({ href, children, title }) => href
          ? <a href={href} title={title} target="_blank" rel="noopener noreferrer">{children}</a>
          : <>{children}</>,
      }}
    >
      {children}
    </ReactMarkdown>
  );
}
