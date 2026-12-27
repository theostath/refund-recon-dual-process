// What a run can be started with, from the options and what is filled in. It touches no document.

/**
 * In replay mode, only cases and settings with saved answers are offered, if the console knows them.
 * `request` is what the start button sends.
 */
export function startChoice(options, form) {
  const usual = options.models.find((one) => one.default);
  const limited = options.mode === "replay" && options.saved_case_ids !== null;
  const clear = new Set(options.clear_case_ids);
  const playable = new Set([...clear, ...(options.saved_case_ids ?? [])]);
  const offered = limited ? options.case_ids.filter((id) => playable.has(id)) : options.case_ids;
  const model = limited ? usual : options.models.find((one) => one.id === form.model) ?? usual;
  const effort = !limited && model.efforts.includes(form.effort) ? form.effort : options.default_effort;
  const cases = form.which === "all" ? offered : form.which === "some" ? offered.filter((id) => form.cases.includes(id)) : [];
  return {
    limited, offered,
    chosen: cases.length,
    clear: cases.filter((id) => clear.has(id)).length,
    request: { case_ids: form.which === "all" && !limited ? null : cases, model: model.id, effort },
  };
}
