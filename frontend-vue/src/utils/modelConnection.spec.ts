import { describe, expect, it } from 'vitest';
import {
  baseUrlPolicyError,
  isLocalOrPrivateHost,
  probeFailureMessage,
  probeSuccessMessage,
} from './modelConnection';

describe('model connection URL policy', () => {
  it('allows https for public hosts and plain http only for loopback or private addresses', () => {
    expect(baseUrlPolicyError('https://api.example.com/v1')).toBeNull();
    expect(baseUrlPolicyError('http://localhost:11434/v1')).toBeNull();
    expect(baseUrlPolicyError('http://127.0.0.1:8000/v1')).toBeNull();
    expect(baseUrlPolicyError('http://192.168.1.20:11434/v1')).toBeNull();
    expect(baseUrlPolicyError('http://10.0.0.5/v1')).toBeNull();
    expect(baseUrlPolicyError('http://[::1]:11434/v1')).toBeNull();

    expect(baseUrlPolicyError('http://api.example.com/v1')).toContain('HTTPS');
    expect(baseUrlPolicyError('http://8.8.8.8/v1')).toContain('HTTPS');
    expect(baseUrlPolicyError('ftp://api.example.com/v1')).toContain('http/https');
    expect(baseUrlPolicyError('https://user:pass@api.example.com/v1')).toContain('账号口令');
  });

  it('recognises private and loopback hosts without resolving DNS', () => {
    expect(isLocalOrPrivateHost('localhost')).toBe(true);
    expect(isLocalOrPrivateHost('172.16.0.1')).toBe(true);
    expect(isLocalOrPrivateHost('172.32.0.1')).toBe(false);
    expect(isLocalOrPrivateHost('api.example.com')).toBe(false);
  });
});

describe('model probe result messages', () => {
  it('distinguishes invalid key, insufficient quota and missing model', () => {
    expect(probeFailureMessage('INVALID_CREDENTIAL', null)).toContain('密钥无效');
    expect(probeFailureMessage('INSUFFICIENT_QUOTA', null)).toContain('余额或额度不足');
    expect(probeFailureMessage('MODEL_NOT_FOUND', null)).toContain('模型不存在');
    // 既有取值仍可读
    expect(probeFailureMessage('TIMEOUT', null)).toContain('超时');
  });

  it('states a successful probe as reachable with the available models', () => {
    expect(probeSuccessMessage([])).toBe('可以连接。');
    expect(probeSuccessMessage(['a', 'b'])).toBe('可以连接，可用模型：a、b');
  });
});
