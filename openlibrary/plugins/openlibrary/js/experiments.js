/**
 * The experiment variants the server assigned this request, from the
 * #ol-experiments JSON block in the page head.
 *
 * @returns {Record<string, string>}
 */
function assignedExperiments() {
    const block = document.getElementById('ol-experiments');
    try {
        return block ? JSON.parse(block.textContent) : {};
    } catch {
        return {};
    }
}

export function getExperiment(experimentName) {
    if (typeof window === 'undefined') {
        return 'control';
    }
    return assignedExperiments()[experimentName] || 'control';
}

if (typeof window !== 'undefined') {
    window.getExperiment = getExperiment;
}
