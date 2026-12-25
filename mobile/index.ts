import { registerRootComponent } from 'expo';

// Boot applies the saved skin before it loads App (src/skin.ts).
import Boot from './src/Boot';

// registerRootComponent calls AppRegistry.registerComponent('main', () => Boot);
// It also ensures that whether you load the app in Expo Go or in a native build,
// the environment is set up appropriately
registerRootComponent(Boot);
