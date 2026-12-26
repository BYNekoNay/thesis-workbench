export function FileField({
  label,
  accept,
  file,
  inputId,
  onPick,
}: {
  label: string;
  accept: string;
  file: File | null;
  inputId?: string;
  onPick: (file: File | null) => void;
}) {
  return (
    <div>
      <p className="mb-1 text-[11px] text-slate-500">{label}</p>
      <label className="inline-flex max-w-full cursor-pointer items-center gap-2 rounded-lg border border-slate-300 bg-white px-2 py-1.5 text-xs text-slate-700 hover:border-slate-400">
        <input
          id={inputId}
          type="file"
          accept={accept}
          className="hidden"
          onChange={(event) => {
            const picked = event.target.files?.[0] ?? null;
            // 允许用户修改本地同名文件后再次选择触发 onChange
            event.currentTarget.value = "";
            onPick(picked);
          }}
        />
        <span className="rounded bg-slate-100 px-1.5 py-0.5 font-medium">选择文件</span>
        <span className="max-w-[160px] truncate">{file ? file.name : "未选择"}</span>
      </label>
    </div>
  );
}
