"use client";

import { type CSSProperties, useEffect, useState } from "react";
import { type AnnouncementContent, adminAnnouncementsApi } from "@/lib/api";

/** An announcement as it's emailed, in a frame of its own. */
export function AnnouncementPreview({
  content,
  className,
  style,
}: {
  content: AnnouncementContent;
  className?: string;
  style?: CSSProperties;
}) {
  const { subject, heading, body, button_label, button_url } = content;
  const [html, setHtml] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    let current = true;
    adminAnnouncementsApi
      .preview({ subject, heading, body, button_label, button_url })
      .then((preview) => {
        if (!current) return;
        // Its links open in a new tab, not in the frame.
        setHtml(preview.html.replace("<head>", '<head><base target="_blank">'));
        setFailed(false);
      })
      .catch(() => {
        if (current) setFailed(true);
      });
    return () => {
      current = false;
    };
  }, [subject, heading, body, button_label, button_url]);

  return (
    <>
      {failed && (
        <p
          style={{
            margin: 0,
            padding: "14px 20px",
            fontFamily: "var(--font-sans)",
            fontSize: "13px",
            color: "var(--color-danger)",
          }}
        >
          Failed to load the preview.
        </p>
      )}
      {html !== null && (
        <iframe
          title="Email preview"
          className={className}
          style={style}
          sandbox="allow-popups allow-popups-to-escape-sandbox"
          srcDoc={html}
        />
      )}
    </>
  );
}
