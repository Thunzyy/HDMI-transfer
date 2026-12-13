// Shared by the live receiver and the last measurement on a sender PC.
function receiverCode(trial) {
  const {bpc, fps, redundancy_pct: extra, profile, codec} = trial;
  if (![bpc, fps, extra].every(Number.isInteger) || bpc < 1 || bpc > 5 ||
      fps < 1 || fps > 360 || extra < 15 || extra > 65) return "";
  const parts = [bpc, fps, extra];
  const block = /^hd([1246])$/.exec(profile)?.[1];
  if (block) parts.push(block);
  if (codec === "rs" || codec === "zones") {
    if (!block || +block > 2 || bpc < 4) return "";
    let flags = codec === "rs" ? "r" : "z";
    if (trial.aligned) flags += "a";
    if (trial.mixed) flags += "m";
    if (trial.interleave > 1) flags += "i" + trial.interleave;
    if (trial.rs_rows) flags += "g" + trial.rs_rows;
    parts.push(flags);
  }
  return parts.join("-");
}
