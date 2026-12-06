/** The "Open in app" link (#963): only a well-formed link to an allowed host
 *  is ever acted on, because any web page can open one. */
import { describe, expect, it } from 'vitest';
import { hostLabel, isConnectLink, parseConnectLink } from './connectLink';

const CODE = 'Ab3_-'.repeat(6) + 'xy'; // 32 characters, the server's alphabet
const link = (host: string, code = CODE) =>
  `kubecoder://connect?host=${encodeURIComponent(host)}&code=${code}`;

describe('parseConnectLink', () => {
  it('reads the host and code the dashboard puts in', () => {
    expect(parseConnectLink(link('https://alice.example.com'))).toEqual({ host: 'https://alice.example.com', code: CODE });
    expect(parseConnectLink(`kubecoder://connect/?code=${CODE}&host=https%3A%2F%2Fa.example.com%3A8443`))
      .toEqual({ host: 'https://a.example.com:8443', code: CODE });
    expect(parseConnectLink(`KUBECODER://CONNECT?host=https%3A%2F%2Fa.example.com&code=${CODE}#x`))
      .toEqual({ host: 'https://a.example.com', code: CODE });
  });

  it.each([
    ['another scheme', `https://connect?host=https%3A%2F%2Fa.example.com&code=${CODE}`],
    ['another action', `kubecoder://task/t1?host=https%3A%2F%2Fa.example.com&code=${CODE}`],
    ['no query', 'kubecoder://connect'],
    ['no host', `kubecoder://connect?code=${CODE}`],
    ['no code', 'kubecoder://connect?host=https%3A%2F%2Fa.example.com'],
    ['a short code', link('https://a.example.com', CODE.slice(1))],
    ['a long code', link('https://a.example.com', CODE + 'a')],
    ['a code with other characters', link('https://a.example.com', CODE.slice(1) + '!')],
    ['a host with a path', link('https://a.example.com/evil')],
    ['a host with a query', link('https://a.example.com?x=1')],
    ['a host with user info', link('https://me@a.example.com')],
    ['a cleartext host', link('http://a.example.com')],
    ['a non-web host', link('javascript://a.example.com')],
    ['a repeated parameter', `${link('https://a.example.com')}&host=https%3A%2F%2Fevil.example.com`],
    ['bad percent-encoding', `kubecoder://connect?host=%E0%A4%A&code=${CODE}`],
    ['an oversized link', `${link('https://a.example.com')}&pad=${'x'.repeat(2100)}`],
  ])('refuses %s', (_name, url) => {
    expect(parseConnectLink(url)).toBeNull();
  });

  it('allows cleartext only for loopback, and only when the build does', () => {
    expect(parseConnectLink(link('http://localhost:6080'), { allowCleartext: true }))
      .toEqual({ host: 'http://localhost:6080', code: CODE });
    expect(parseConnectLink(link('http://localhost:6080'), { allowCleartext: false })).toBeNull();
    expect(parseConnectLink(link('http://192.168.1.5:6080'), { allowCleartext: true })).toBeNull();
  });
});

describe('isConnectLink', () => {
  it('tells connect links, valid or not, from every other link', () => {
    expect(isConnectLink(link('http://a.example.com'))).toBe(true);
    expect(isConnectLink('kubecoder://connect')).toBe(true);
    expect(isConnectLink('kubecoder://connectx')).toBe(false);
    expect(isConnectLink('kubecoder://task/t1')).toBe(false);
    expect(isConnectLink('')).toBe(false);
  });
});

it('shows a host without its scheme', () => {
  expect(hostLabel('https://alice.example.com')).toBe('alice.example.com');
  expect(hostLabel('http://localhost:6080')).toBe('localhost:6080');
});
