// 通用设置中心：基础设置由核心提供，可选能力由后端插件描述动态渲染。
import { api } from './ws.js';

let activePlugin = null;
let pluginConfigFile = null;

const settingsModal = document.querySelector('#settingsModal');
const pluginModal = document.querySelector('#pluginConfigModal');
const pluginInput = document.querySelector('#pluginConfigInput');
const pluginName = document.querySelector('#pluginConfigName');
const pluginResult = document.querySelector('#pluginConfigResult');
const pluginSubmit = document.querySelector('#pluginConfigSubmit');

export function onProviderStatus(provider){
  const p = provider || {configured: false};
  const selectedModel = p.model || '';
  const providerLabel = ({anthropic: 'Anthropic', kimi: 'Kimi-compatible', custom: 'Custom'})[p.provider_id] || 'Model service';
  const modelLabel = selectedModel || providerLabel;
  document.querySelector('#settingsBtn').dataset.state = p.configured ? 'ready' : 'missing';
  document.querySelector('#settingsProviderSummary').textContent = p.configured
    ? `${modelLabel} · ${p.fingerprint || '已连接'}`
    : '尚未连接模型服务';
  document.querySelector('#providerBadge').textContent = modelLabel;
}

export function onSettingsDeviceStatus(device){
  const d = device || {};
  const detail = d.detail || {};
  const selected = (d.devices || []).find(item => item.serial === d.selected_serial) || {};
  const model = detail.model || selected.model || '';
  document.querySelector('#settingsDeviceSummary').textContent = d.status === 'ready'
    ? `${model || 'Android 设备'} · 已连接`
    : '尚未连接可用设备';
}

function closeKey(){
  document.querySelector('#keyModal').classList.add('hidden');
  document.querySelector('#keyInput').value = '';
  document.querySelector('#baseUrlInput').value = '';
  document.querySelector('#modelInput').value = '';
  document.querySelector('#keyError').classList.add('hidden');
}

function openKey(){
  settingsModal.classList.add('hidden');
  document.querySelector('#keyModal').classList.remove('hidden');
  document.querySelector('#keyInput').focus();
}

function pluginCard(plugin){
  const card = document.createElement('div');
  card.className = 'settings-card';
  const icon = document.createElement('span');
  icon.className = 'settings-card-icon';
  icon.textContent = '＋';
  const copy = document.createElement('span');
  copy.className = 'settings-card-copy';
  const name = document.createElement('strong');
  name.textContent = plugin.name || plugin.id;
  const summary = document.createElement('small');
  summary.textContent = plugin.summary || plugin.description || '可选能力';
  copy.append(name, summary);
  const button = document.createElement('button');
  button.className = 'secondary-button';
  button.textContent = '配置';
  button.disabled = !plugin.settings || plugin.settings.type !== 'file_import';
  button.onclick = () => openPlugin(plugin);
  card.append(icon, copy, button);
  return card;
}

async function loadPlugins(){
  const list = document.querySelector('#pluginSettingsList');
  const error = document.querySelector('#settingsError');
  error.classList.add('hidden');
  try {
    const response = await api.settingsPlugins();
    const plugins = response.plugins || [];
    list.innerHTML = '';
    if (!plugins.length){
      const empty = document.createElement('div');
      empty.className = 'settings-empty';
      empty.textContent = '暂无已安装的可配置能力';
      list.appendChild(empty);
      return;
    }
    plugins.forEach(plugin => list.appendChild(pluginCard(plugin)));
  } catch (e){
    error.textContent = '无法读取已安装能力，请稍后再试';
    error.classList.remove('hidden');
  }
}

function resetPluginFile(){
  pluginConfigFile = null;
  pluginInput.value = '';
  pluginName.textContent = (activePlugin && activePlugin.settings.input_label) || '选择配置文件';
  pluginSubmit.disabled = true;
  pluginSubmit.textContent = (activePlugin && activePlugin.settings.action_label) || '应用配置';
  pluginResult.textContent = '';
  pluginResult.className = 'config-result hidden';
}

function openPlugin(plugin){
  activePlugin = plugin;
  const config = plugin.settings || {};
  settingsModal.classList.add('hidden');
  document.querySelector('#pluginConfigBadge').textContent = plugin.name || '可选能力';
  document.querySelector('#pluginConfigTitle').textContent = config.title || '能力配置';
  document.querySelector('#pluginConfigCopy').textContent = config.copy || plugin.description || '';
  document.querySelector('#pluginConfigHelp').textContent = config.help || '';
  pluginInput.accept = config.accept || '';
  resetPluginFile();
  pluginModal.classList.remove('hidden');
}

document.querySelector('#settingsBtn').onclick = async () => {
  settingsModal.classList.remove('hidden');
  await loadPlugins();
};
document.querySelector('#settingsClose').onclick = () => settingsModal.classList.add('hidden');
document.querySelector('#providerSettingsOpen').onclick = openKey;
document.querySelector('#deviceSettingsOpen').onclick = () => {
  settingsModal.classList.add('hidden');
  document.querySelector('#deviceStatus').click();
};
document.querySelector('#keyCancel').onclick = closeKey;
document.querySelector('#keySubmit').onclick = async () => {
  const providerId = document.querySelector('#providerSelect').value;
  const key = document.querySelector('#keyInput').value.trim();
  const baseUrl = document.querySelector('#baseUrlInput').value.trim();
  const model = document.querySelector('#modelInput').value.trim();
  const error = document.querySelector('#keyError');
  error.classList.add('hidden');
  const button = document.querySelector('#keySubmit');
  button.disabled = true;
  button.textContent = '连接中…';
  try {
    const resp = await api.setModelProvider(providerId, key, baseUrl, model);
    if (!resp.ok){
      error.textContent = resp.error || '连接失败';
      error.classList.remove('hidden');
      return;
    }
    onProviderStatus(resp.provider);
    closeKey();
  } catch (e){
    error.textContent = '无法连接本机 Companion，请稍后再试';
    error.classList.remove('hidden');
  } finally {
    button.disabled = false;
    button.textContent = '保存并连接';
  }
};

document.querySelector('#pluginConfigClose').onclick = () => pluginModal.classList.add('hidden');
pluginInput.onchange = () => {
  pluginConfigFile = pluginInput.files[0] || null;
  pluginName.textContent = pluginConfigFile
    ? pluginConfigFile.name
    : ((activePlugin && activePlugin.settings.input_label) || '选择配置文件');
  pluginSubmit.disabled = !pluginConfigFile;
  pluginResult.className = 'config-result hidden';
};
pluginSubmit.onclick = async () => {
  if (!activePlugin || !pluginConfigFile) return;
  pluginSubmit.disabled = true;
  pluginSubmit.textContent = '校验并应用中…';
  pluginResult.className = 'config-result hidden';
  try {
    const resp = await api.importPluginConfig(activePlugin.id, pluginConfigFile);
    if (!resp.ok){
      pluginResult.textContent = resp.error || '配置失败';
      pluginResult.className = 'config-result error';
      return;
    }
    pluginResult.textContent = resp.message || '配置已生效';
    pluginResult.className = 'config-result success';
    pluginConfigFile = null;
    pluginInput.value = '';
    pluginSubmit.textContent = '已完成';
  } catch (e){
    pluginResult.textContent = '无法连接本机 Companion，请稍后再试';
    pluginResult.className = 'config-result error';
  } finally {
    if (pluginConfigFile){
      pluginSubmit.disabled = false;
      pluginSubmit.textContent = (activePlugin.settings && activePlugin.settings.action_label) || '应用配置';
    }
  }
};
