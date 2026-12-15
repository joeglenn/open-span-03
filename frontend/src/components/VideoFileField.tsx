import type { Ref } from "react";

import { Field } from "@/components/ui/field";
import { Input } from "@/components/ui/input";

/**
 * The file field of every "upload a video" form (the Library): one place for the
 * accepted types and the look. The server decides what a video is (ffprobe) and refuses
 * the rest with `upload.unsupported_type`; the limits (`upload.too_large`, `upload.busy`)
 * come back as problems the form shows with `problemLine`.
 */
export function VideoFileField({
  error,
  onFile,
  inputRef,
  label = "Video file",
}: {
  error?: string | undefined;
  onFile: (file: File | null) => void;
  inputRef?: Ref<HTMLInputElement>;
  label?: string;
}) {
  return (
    <Field label={label} error={error} hint="MP4, WebM or MOV">
      {(control) => (
        // Firefox lays the file input's inner button and text out wider than a phone: clip them.
        <div className="-m-1 min-w-0 overflow-x-clip p-1">
        <Input
          {...control}
          ref={inputRef}
          type="file"
          accept="video/*"
          className="overflow-hidden py-2 file:mr-3 file:rounded-md file:border-0 file:bg-surface-2 file:px-2 file:text-sm file:text-text"
          onChange={(e) => {
            onFile(e.target.files?.[0] ?? null);
          }}
        />
        </div>
      )}
    </Field>
  );
}
