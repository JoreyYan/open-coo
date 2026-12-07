/** When each model route stops to compact its conversation.
 *
 * The Gemini routes compact early (11% of the window, keeping 3%) to hold down what every chat step resends.
 * Mail, the hourly review and background work stay on DeepSeek and read whole task ledgers inside one turn; under
 * that same early threshold a single mail stopped several times to compact and ran into its time limit. Those
 * routes keep the roomier 50% / 20% they had before the Gemini switch. */
export function compactionConfig(config,env=process.env) {
  const early=Boolean(config.geminiEnabled) && !config.sandbox
  const base={thresholdRatio:Number(env.SOAI_COMPACT_THRESHOLD_RATIO??(early?0.11:0.5)),
    retainRatio:Number(env.SOAI_COMPACT_RETAIN_RATIO??(early?0.03:0.2))}
  const ownRoute=Boolean(config.geminiEnabled) && config.backgroundProvider && config.backgroundModel
    && !(config.backgroundProvider===config.provider && config.backgroundModel===config.model)
  if (!ownRoute) return base
  return {...base,modelPolicies:[{provider:config.backgroundProvider,model:config.backgroundModel,
    thresholdRatio:Number(env.SOAI_BACKGROUND_COMPACT_THRESHOLD_RATIO??0.5),
    retainRatio:Number(env.SOAI_BACKGROUND_COMPACT_RETAIN_RATIO??0.2)}]}
}
